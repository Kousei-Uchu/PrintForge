"""Find the owner's slicer presets on disk and bring them into Forge in one go (0.43.0).

Before this, every machine / process / filament profile had to be exported from the slicer, then its full path typed into Forge, one at a
time, and every printer typed in by hand. The slicers already keep the owner's presets in a known folder, so Forge now:

  1. looks in the slicer's user folder (`<root>/user/<account>/{machine,process,filament}/*.json`),
  2. turns each preset into a *full* settings file by following its `inherits` chain through the slicer's own system presets
     (a user preset on disk is only the differences from its parent, which the slicers refuse as input),
  3. registers the full file as a profile (re-importing refreshes it, so "changed on disk since it was registered" goes away),
  4. makes a printer from each machine profile (name, nozzle, bed size) unless one with that name already exists.

Nothing in the slicer's folders is ever written. The resolved copies go to Forge's own data folder. The folder layout is from knowledge of
Orca Slicer and Bambu Studio, not checked on the owner's machine; every step reports what it could not do instead of guessing.
"""
from __future__ import annotations

import json
import logging
import os
import platform
import re
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import AppConfig
from app.core.exceptions import InvalidOperationError
from app.models.audit_log import record_audit
from app.models.production import Printer
from app.models.slicing import PROFILE_KINDS, SLICERS, SlicerProfile
from app.services.environment import detect_slicers, orca_preset_roots
from app.services.slicing.service import _sha256

log = logging.getLogger("forge.slicing.discover")

_APP_DIR = {"orcaslicer": "OrcaSlicer", "bambu_studio": "BambuStudio"}
_MAX_CHAIN = 12                 # an inherits chain is two or three deep in practice; this only stops a loop
_MAX_FILES = 3000


def preset_roots(slicer: str) -> list[Path]:
    """Where this slicer keeps user presets and downloaded system presets (`<root>/user/...`, `<root>/system/...`)."""
    if slicer == "orcaslicer":
        return orca_preset_roots()
    name = _APP_DIR[slicer]
    home = Path.home()
    if os.name == "nt":
        base = os.environ.get("APPDATA")
        return [Path(base) / name if base else home / "AppData" / "Roaming" / name]
    if platform.system() == "Darwin":
        return [home / "Library" / "Application Support" / name]
    return [home / ".config" / name]


def _system_dirs(slicer: str, cfg: AppConfig | None, roots: list[Path] | None, extra: list[Path] | None) -> list[Path]:
    dirs: list[Path] = [r / "system" for r in (roots if roots is not None else preset_roots(slicer))]
    if cfg is not None:
        exe = detect_slicers(cfg).get(slicer, {}).get("path")
        if exe:
            base = Path(exe).resolve().parent
            dirs += [base / "resources" / "profiles", base.parent / "Resources" / "profiles", base.parent / "resources" / "profiles"]
    return dirs + list(extra or [])


def _read(p: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


class SystemIndex:
    """name -> file for the slicer's own presets, per kind. Built lazily, once per request."""

    def __init__(self, dirs: list[Path]):
        self.by_kind: dict[str, dict[str, Path]] = {k: {} for k in PROFILE_KINDS}
        self.dirs = dirs
        seen = 0
        for d in dirs:
            if not d.is_dir():
                continue
            for kind in PROFILE_KINDS:
                for f in d.glob(f"*/{kind}/*.json"):
                    seen += 1
                    if seen > 40000:
                        return
                    self.by_kind[kind].setdefault(f.stem, f)

    def find(self, kind: str, name: str) -> Path | None:
        return self.by_kind.get(kind, {}).get(name)


def resolve_full(path: Path, kind: str, index: SystemIndex, user_dirs: dict[str, Path] | None = None) -> tuple[dict[str, Any] | None, list[str]]:
    """The preset with every inherited setting filled in (child wins). Returns (settings, notes); settings is None when the chain cannot be
    followed, in which case the notes say which parent was missing."""
    notes: list[str] = []
    chain: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = _read(path)
    seen: set[str] = set()
    while cur is not None and len(chain) < _MAX_CHAIN:
        chain.append(cur)
        parent = str(cur.get("inherits") or "").strip()
        if not parent:
            break
        if parent in seen:
            notes.append(f"'{parent}' inherits from itself")
            break
        seen.add(parent)
        pf = index.find(kind, parent)
        if pf is None and user_dirs:
            cand = user_dirs.get(parent)
            pf = cand if cand and cand.is_file() else None
        if pf is None:
            notes.append(f"its parent preset '{parent}' was not found in the slicer's own presets")
            return None, notes
        cur = _read(pf)
        if cur is None:
            notes.append(f"its parent preset '{parent}' could not be read")
            return None, notes
    merged: dict[str, Any] = {}
    for layer in reversed(chain):
        merged.update(layer)
    merged["inherits"] = ""
    return merged, notes


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._ -]+", "_", name).strip(" .")[:120] or "profile"


def scan(slicer: str, cfg: AppConfig | None = None, *, roots: list[Path] | None = None, extra_system: list[Path] | None = None) -> dict[str, Any]:
    """Everything the slicer's user folder holds, with what Forge could do with each preset. Read only."""
    if slicer not in SLICERS:
        raise InvalidOperationError(f"slicer must be one of {', '.join(SLICERS)}")
    rts = roots if roots is not None else preset_roots(slicer)
    index = SystemIndex(_system_dirs(slicer, cfg, rts, extra_system))
    items: list[dict[str, Any]] = []
    for root in rts:
        for kind in PROFILE_KINDS:
            for f in sorted((root / "user").glob(f"*/{kind}/*.json"))[:_MAX_FILES]:
                data = _read(f)
                if data is None:
                    continue
                name = str(data.get("name") or f.stem)
                inherits = str(data.get("inherits") or "").strip()
                items.append({"slicer": slicer, "kind": kind, "name": name, "path": str(f), "inherits": inherits or None, "mtime": f.stat().st_mtime,
                              "needs_parent": bool(inherits)})
    return {"slicer": slicer, "searched": [str(r / "user") for r in rts], "system_presets_known": {k: len(v) for k, v in index.by_kind.items()},
            "items": items}


def _first_number(v: Any) -> float | None:
    if isinstance(v, (list, tuple)):
        v = v[0] if v else None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def printer_facts(machine: dict[str, Any]) -> dict[str, Any]:
    """Bed size, height and nozzle from a full machine preset. Missing values stay None (never guessed)."""
    xs: list[float] = []
    ys: list[float] = []
    area = machine.get("printable_area")
    if isinstance(area, str):
        area = [a for a in re.split(r"[,\n]", area) if a.strip()]
    for pt in area or []:
        m = re.match(r"\s*(-?[\d.]+)\s*x\s*(-?[\d.]+)\s*$", str(pt))
        if m:
            xs.append(float(m.group(1)))
            ys.append(float(m.group(2)))
    bx = round(max(xs) - min(xs), 2) if xs else None
    by = round(max(ys) - min(ys), 2) if ys else None
    return {"build_volume_x": bx if bx and bx > 0 else None, "build_volume_y": by if by and by > 0 else None,
            "build_volume_z": _first_number(machine.get("printable_height")) or None,
            "nozzle_diameter_mm": _first_number(machine.get("nozzle_diameter")) or None,
            "model": machine.get("printer_model") or None}


def import_presets(s: Session, cfg: AppConfig, slicer: str, items: list[dict[str, str]] | None = None, *, create_printers: bool = True,
                   roots: list[Path] | None = None, extra_system: list[Path] | None = None, actor: str = "local") -> dict[str, Any]:
    """Register the chosen presets (all found when `items` is None). Each item is {"path", "kind"}. Returns what was added, refreshed, skipped and
    which printers were made. The caller commits."""
    if slicer not in SLICERS:
        raise InvalidOperationError(f"slicer must be one of {', '.join(SLICERS)}")
    rts = roots if roots is not None else preset_roots(slicer)
    found = scan(slicer, cfg, roots=rts, extra_system=extra_system)["items"]
    if items is not None:
        want = {(i["path"], i["kind"]) for i in items}
        found = [f for f in found if (f["path"], f["kind"]) in want]
    index = SystemIndex(_system_dirs(slicer, cfg, rts, extra_system))
    user_dirs = {Path(f["path"]).stem: Path(f["path"]) for f in found}
    out_dir = cfg.data_dir / "slicer_profiles" / slicer
    added: list[dict[str, Any]] = []
    refreshed: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    printers: list[dict[str, Any]] = []
    machine_rows: list[tuple[SlicerProfile, dict[str, Any]]] = []
    for f in found:
        kind, name = f["kind"], f["name"]
        full, notes = resolve_full(Path(f["path"]), kind, index, {k: v for k, v in user_dirs.items()})
        if full is None or len(full) < 3:
            skipped.append({"name": name, "kind": kind, "reason": "; ".join(notes) or "the preset is too small to be a full settings file"})
            continue
        dest = out_dir / kind / f"{_safe(name)}.json"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(full, indent=2, ensure_ascii=False), encoding="utf-8")
        row = s.scalar(select(SlicerProfile).where(SlicerProfile.slicer == slicer, SlicerProfile.kind == kind, SlicerProfile.name == name))
        digest = _sha256(dest)
        if row is None:
            row = SlicerProfile(slicer=slicer, kind=kind, name=name, path=str(dest.resolve()), sha256=digest,
                                note=f"imported from {f['path']}" + (f" (settings inherited from '{f['inherits']}')" if f["inherits"] else ""))
            s.add(row)
            s.flush()
            added.append({"id": row.id, "name": name, "kind": kind})
        else:
            changed = row.sha256 != digest or row.path != str(dest.resolve())
            row.path, row.sha256 = str(dest.resolve()), digest
            row.note = f"imported from {f['path']}" + (f" (settings inherited from '{f['inherits']}')" if f["inherits"] else "")
            s.flush()
            if changed:
                refreshed.append({"id": row.id, "name": name, "kind": kind})
        record_audit(s, actor_type="user", actor_id=actor, action="slicing.profile_import", resource_type="slicer_profile", resource_id=row.id,
                     operation={"slicer": slicer, "kind": kind, "source": f["path"]})
        if kind == "machine":
            machine_rows.append((row, full))
    if create_printers:
        for row, full in machine_rows:
            if s.scalar(select(Printer.id).where(Printer.name == row.name)) or s.scalar(select(Printer.id).where(Printer.slicer_profile_id == row.id)):
                continue
            facts = printer_facts(full)
            p = Printer(name=row.name, slicer_backend=slicer, slicer_profile_id=row.id, **facts)
            s.add(p)
            s.flush()
            record_audit(s, actor_type="user", actor_id=actor, action="printer.create", resource_type="printer", resource_id=p.id,
                         operation={"from_profile": row.id})
            printers.append({"id": p.id, "name": p.name, **{k: v for k, v in facts.items() if v}})
    return {"slicer": slicer, "added": added, "refreshed": refreshed, "skipped": skipped, "printers_created": printers,
            "found": len(found)}
