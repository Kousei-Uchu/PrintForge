"""File moves for scripts: guarded, journalled, undoable, never a delete (DECISIONS D60).

The central FileManager only COPIES, by design (originals are never touched by the agent). Scripts are the owner's own bulk tool and the owner asked for
moves, so this is a deliberate, narrow exception with these rules, all enforced here:
- the destination must be inside `filesystem.allowed_write_roots` (symlinks resolved), so with none configured nothing can move;
- only a loose file that the library scanned can move (never a file inside a zip);
- an existing file is never overwritten (a name clash gets a number); the move is verified by SHA-256 when it crosses drives and the original is removed only after;
- a "removal" is a move into `<write root>/_forge_quarantine/<batch>/` and hides the asset; nothing is deleted;
- every move is recorded in `file_moves` and audited, and `undo_batch` puts the files back;
- dry run changes nothing and reports what would happen, including refusals.
"""
from __future__ import annotations

import hashlib
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import AppConfig
from app.core.exceptions import ForgeError, PermissionDeniedError
from app.models.asset import Asset
from app.models.audit_log import record_audit
from app.models.library import FileMove
from app.services.files.manager import FileManager, sanitize_component

QUARANTINE = "_forge_quarantine"


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _transfer(src: Path, dst: Path) -> None:
    """Rename when on the same drive, else copy, verify, then remove the original."""
    try:
        os.replace(src, dst)
        return
    except OSError:
        pass
    shutil.copy2(src, dst)
    if _sha(dst) != _sha(src):
        dst.unlink(missing_ok=True)
        raise ForgeError("the copy did not match the original, so nothing was moved")
    src.unlink()


def move_asset(s: Session, cfg: AppConfig, a: Asset, dest_dir: str, *, new_name: str | None, batch: str, kind: str = "move", dry_run: bool = True) -> dict[str, Any]:
    out: dict[str, Any] = {"asset_id": a.id, "from": a.physical_path, "kind": kind}
    try:
        if a.source_type != "file":
            raise ForgeError("only a loose file can be moved, not a file inside a zip")
        src = Path(a.physical_path)
        if not src.is_file():
            raise ForgeError("the file is not at its recorded place any more (scan again)")
        fm = FileManager(cfg)
        target_dir = fm.check_write_path(dest_dir)
        name = sanitize_component(new_name or a.filename)
        dst = fm._unique(target_dir, name)
        out["to"] = str(dst)
        if dst.resolve() == src.resolve():
            raise ForgeError("it is already there")
        if dry_run:
            out["status"] = "planned"
            return out
        target_dir.mkdir(parents=True, exist_ok=True)
        _transfer(src, dst)
        a.physical_path = a.virtual_path = str(dst)
        a.filename = dst.name
        if kind == "quarantine":
            a.hidden = True
        s.add(FileMove(batch=batch, asset_id=a.id, from_path=str(src), to_path=str(dst), sha256=a.sha256, kind=kind))
        record_audit(s, actor_type="user", action="scripting.file_" + kind, resource_type="asset", resource_id=a.id, operation={"from": str(src), "to": str(dst), "batch": batch})
        out["status"] = "done"
    except (ForgeError, PermissionDeniedError, OSError) as exc:
        out["status"] = "error"
        out["error"] = str(exc)
    return out


def quarantine_dir(cfg: AppConfig, batch: str) -> str:
    roots = FileManager(cfg).write_roots()
    if not roots:
        raise PermissionDeniedError("No write location is configured (filesystem.allowed_write_roots), so nothing can be moved.")
    return str(roots[0] / QUARANTINE / batch)


def undo_batch(s: Session, cfg: AppConfig, batch: str, *, dry_run: bool = True) -> list[dict[str, Any]]:
    """Put the files of one batch back where they came from (newest move first). A file whose old place is taken, or that is gone, is reported and left."""
    rows = s.scalars(select(FileMove).where(FileMove.batch == batch, FileMove.undone_at.is_(None)).order_by(FileMove.id.desc())).all()
    res: list[dict[str, Any]] = []
    for m in rows:
        r: dict[str, Any] = {"asset_id": m.asset_id, "from": m.to_path, "to": m.from_path}
        src, dst = Path(m.to_path), Path(m.from_path)
        if not src.is_file():
            r.update(status="error", error="the moved file is not there any more")
        elif dst.exists():
            r.update(status="error", error="something is already at the old place")
        elif dry_run:
            r["status"] = "planned"
        else:
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                _transfer(src, dst)
                a = s.get(Asset, m.asset_id) if m.asset_id else None
                if a is not None:
                    a.physical_path = a.virtual_path = str(dst)
                    a.filename = dst.name
                    if m.kind == "quarantine":
                        a.hidden = False
                m.undone_at = datetime.now(timezone.utc)
                record_audit(s, actor_type="user", action="scripting.file_undo", resource_type="asset", resource_id=m.asset_id, operation={"from": m.to_path, "to": m.from_path, "batch": batch})
                r["status"] = "done"
            except (ForgeError, OSError) as exc:
                r.update(status="error", error=str(exc))
        res.append(r)
    return res
