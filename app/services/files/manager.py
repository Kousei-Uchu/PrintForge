"""Central file-management service (spec 12.5, 17.2).

Every write the agent (or a job) makes to disk goes through here. The rules, enforced in code rather than in a prompt:
  * writes only inside ``filesystem.allowed_write_roots`` (symlinks are resolved before the check, so a link cannot
    lead out of a root); with no roots configured nothing can be written;
  * copying only: originals are never moved, renamed, overwritten or deleted by this service;
  * an existing file is never overwritten; a collision gets a numeric suffix;
  * files are copied to a temporary name, verified by SHA-256, then given their final name;
  * names are made safe for Windows (illegal characters, reserved device names, trailing dots/spaces, length);
  * every operation is audited.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import AppConfig
from app.core.exceptions import InvalidOperationError, PermissionDeniedError
from app.models.audit_log import record_audit
from app.utils.paths import is_within

_ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
MAX_NAME = 120
PRODUCT_SUBDIRS = ("Source", "Projects", "GCode", "Statistics", "Thumbnails")


def sanitize_component(name: str, fallback: str = "unnamed") -> str:
    """Make one path component safe on Windows (and everywhere else)."""
    n = _ILLEGAL.sub("_", name or "").strip().rstrip(". ")
    n = re.sub(r"\s+", " ", n)
    if not n or set(n) <= {"."}:
        n = fallback
    stem = n.split(".")[0].upper()
    if stem in _RESERVED:
        n = "_" + n
    if len(n) > MAX_NAME:
        base, dot, ext = n.rpartition(".")
        if dot and 0 < len(ext) <= 10:
            n = base[: MAX_NAME - len(ext) - 1].rstrip(". ") + "." + ext
        else:
            n = n[:MAX_NAME].rstrip(". ")
    return n


def sanitize_stem(text: str | None, fallback: str) -> str:
    """Name part for the {SKU}_{ProductName}_{Variant}_{Printer}_{Profile} convention: words joined with hyphens."""
    t = re.sub(r"[^\w]+", "-", text or "", flags=re.UNICODE).strip("-_")
    return t[:40] or fallback


def _sha256(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for b in iter(lambda: f.read(chunk), b""):
            h.update(b)
    return h.hexdigest()


class FileManager:
    def __init__(self, cfg: AppConfig):
        self.cfg = cfg

    # ------------------------------------------------------------------ roots and checks
    def write_roots(self) -> list[Path]:
        return [Path(r) for r in self.cfg.filesystem.allowed_write_roots]

    def library_root(self) -> Path:
        roots = self.write_roots()
        if not roots:
            raise PermissionDeniedError("No write location is configured. Set filesystem.allowed_write_roots in config.yaml; "
                                        "Forge never writes anywhere else.")
        return roots[0]

    def check_write_path(self, path: str | os.PathLike[str]) -> Path:
        """Return the absolute path if it is inside an allowed write root, else raise. Resolves symlinks first."""
        roots = self.write_roots()
        if not roots:
            raise PermissionDeniedError("No write location is configured (filesystem.allowed_write_roots).")
        raw = os.fspath(path)
        if "\x00" in raw:
            raise PermissionDeniedError("Invalid path")
        p = Path(os.path.abspath(raw))
        real_roots = [Path(os.path.realpath(r)) for r in roots]
        # realpath of the deepest existing ancestor resolves any symlink in the part that exists
        probe = p
        while not probe.exists() and probe.parent != probe:
            probe = probe.parent
        resolved = Path(os.path.realpath(probe)) / p.relative_to(probe)
        if not (is_within(p, roots) and is_within(resolved, real_roots)):
            raise PermissionDeniedError(f"{raw} is outside the allowed write locations")
        return p

    # ------------------------------------------------------------------ operations
    def ensure_dir(self, session: Session, path: str | os.PathLike[str], actor_type: str = "ai_tool_call",
                   actor_id: str | None = None) -> Path:
        p = self.check_write_path(path)
        existed = p.is_dir()
        if p.exists() and not existed:
            raise InvalidOperationError(f"{p} exists and is not a directory")
        p.mkdir(parents=True, exist_ok=True)
        if not existed:
            record_audit(session, actor_type=actor_type, actor_id=actor_id, action="file.mkdir", resource_type="path",
                         resource_id=str(p), operation={"path": str(p)})
        return p

    @staticmethod
    def _unique(directory: Path, name: str) -> Path:
        cand = directory / name
        if not cand.exists():
            return cand
        stem, dot, ext = name.rpartition(".") if "." in name[1:] else (name, "", "")
        for i in range(2, 1000):
            cand = directory / (f"{stem}-{i}{dot}{ext}" if dot else f"{name}-{i}")
            if not cand.exists():
                return cand
        raise InvalidOperationError("could not find a free file name")

    def copy_file(self, session: Session, source: str | os.PathLike[str], dest_dir: str | os.PathLike[str],
                  name: str | None = None, *, expected_sha256: str | None = None, actor_type: str = "ai_tool_call",
                  actor_id: str | None = None, purpose: str = "copy") -> dict[str, Any]:
        src = Path(os.path.abspath(os.fspath(source)))
        if not src.is_file():
            raise InvalidOperationError(f"source file not found: {src}")
        ddir = self.check_write_path(dest_dir)
        if ddir.exists() and not ddir.is_dir():
            raise InvalidOperationError(f"{ddir} is not a directory")
        ddir.mkdir(parents=True, exist_ok=True)
        if is_within(src, [ddir]) and src.parent == ddir and name is None:
            raise InvalidOperationError("the file is already in that folder")
        final_name = sanitize_component(name or src.name)
        tmp = ddir / f".forge-tmp-{uuid.uuid4().hex}"
        try:
            shutil.copy2(src, tmp)
            src_hash, tmp_hash = _sha256(src), _sha256(tmp)
            if src_hash != tmp_hash:
                raise InvalidOperationError("copy verification failed: checksums differ")
            if expected_sha256 and src_hash != expected_sha256:
                raise InvalidOperationError("the file changed since it was indexed (checksum mismatch); re-scan it first")
            target = self._unique(ddir, final_name)
            while True:                                   # never overwrite: link() fails if the name exists
                try:
                    os.link(tmp, target)
                    break
                except FileExistsError:
                    target = self._unique(ddir, final_name)
                except OSError:                           # filesystem without hard links: check-then-rename
                    if target.exists():
                        target = self._unique(ddir, final_name)
                        continue
                    os.replace(tmp, target)
                    break
        finally:
            tmp.unlink(missing_ok=True)
        record_audit(session, actor_type=actor_type, actor_id=actor_id, action=f"file.{purpose}", resource_type="path",
                     resource_id=str(target), operation={"source": str(src), "destination": str(target)},
                     result={"sha256": src_hash, "bytes": target.stat().st_size,
                             "renamed_to_avoid_overwrite": target.name != final_name})
        return {"destination": str(target), "sha256": src_hash, "bytes": target.stat().st_size,
                "renamed_to_avoid_overwrite": target.name != final_name}

    def write_text(self, session: Session, dest_dir: str | os.PathLike[str], name: str, text: str, *,
                   actor_type: str = "ai_tool_call", actor_id: str | None = None, purpose: str = "write") -> dict[str, Any]:
        ddir = self.check_write_path(dest_dir)
        ddir.mkdir(parents=True, exist_ok=True)
        final_name = sanitize_component(name)
        tmp = ddir / f".forge-tmp-{uuid.uuid4().hex}"
        try:
            tmp.write_text(text, encoding="utf-8", newline="")
            target = self._unique(ddir, final_name)
            while True:
                try:
                    os.link(tmp, target)
                    break
                except FileExistsError:
                    target = self._unique(ddir, final_name)
                except OSError:
                    if target.exists():
                        target = self._unique(ddir, final_name)
                        continue
                    os.replace(tmp, target)
                    break
        finally:
            tmp.unlink(missing_ok=True)
        record_audit(session, actor_type=actor_type, actor_id=actor_id, action=f"file.{purpose}", resource_type="path",
                     resource_id=str(target), operation={"destination": str(target)}, result={"bytes": target.stat().st_size})
        return {"destination": str(target), "bytes": target.stat().st_size,
                "renamed_to_avoid_overwrite": target.name != final_name}
