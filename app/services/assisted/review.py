"""Slicer-settings double-check for an assisted slice (milestone 3, slice 2).

Reads the *registered* profile files (read-only) and lists the settings that decide cost and print quality, each with a verdict:
`ok`, `check` (looks off compared with the printer / filament in Forge, or is unusual) or `missing` (the key is not in the profile).
Values are never guessed: a key that is absent is reported as absent.

Key names (`layer_height`, `sparse_infill_density`, `nozzle_diameter`, `printable_area`, `filament_density`, ...) are the ones Orca Slicer and
Bambu Studio write into exported profile JSON. They have not been checked against the owner's installed versions (DECISIONS D37); a key a
version names differently simply shows as `missing`.

Editing never changes a registered file: `create_override` writes a modified COPY into Forge's data folder and registers it as a new profile.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import AppConfig
from app.core.exceptions import InvalidOperationError, NotFoundError
from app.models.audit_log import record_audit
from app.models.production import Filament, Printer
from app.models.slicing import SlicerProfile
from app.services.slicing import service as slicing

# (key, label, kind). Only these keys (and keys already present in the file) can be changed through Forge.
REVIEW_KEYS: dict[str, list[tuple[str, str]]] = {
    "process": [("layer_height", "Layer height (mm)"), ("initial_layer_print_height", "First layer height (mm)"),
                ("wall_loops", "Wall loops"), ("top_shell_layers", "Top shell layers"), ("bottom_shell_layers", "Bottom shell layers"),
                ("sparse_infill_density", "Infill density"), ("sparse_infill_pattern", "Infill pattern"),
                ("enable_support", "Supports on (1/0)"), ("brim_type", "Brim"), ("enable_prime_tower", "Prime tower on (1/0)")],
    "machine": [("printer_model", "Printer model"), ("nozzle_diameter", "Nozzle diameter (mm)"), ("printable_area", "Bed outline"),
                ("printable_height", "Build height (mm)")],
    "filament": [("filament_type", "Material"), ("filament_density", "Density (g/cm3)"), ("filament_diameter", "Filament diameter (mm)"),
                 ("nozzle_temperature", "Nozzle temperature (C)"), ("filament_flow_ratio", "Flow ratio")],
}


def _first(v: Any) -> Any:
    return v[0] if isinstance(v, list) and v else v


def _num(v: Any) -> float | None:
    v = _first(v)
    if v is None:
        return None
    m = re.search(r"-?\d+(?:\.\d+)?", str(v))
    return float(m.group()) if m else None


def _bed(v: Any) -> tuple[float, float] | None:
    """printable_area is a list like ["0x0", "256x0", "256x256", "0x256"]."""
    if not isinstance(v, list) or len(v) < 3:
        return None
    pts = []
    for p in v:
        m = re.match(r"\s*(-?\d+(?:\.\d+)?)\s*x\s*(-?\d+(?:\.\d+)?)\s*$", str(p))
        if not m:
            return None
        pts.append((float(m.group(1)), float(m.group(2))))
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return max(xs) - min(xs), max(ys) - min(ys)


def _display(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, list):
        return ", ".join(str(x) for x in v[:6]) + (" ..." if len(v) > 6 else "")
    return str(v)


def load_profile_json(p: SlicerProfile) -> dict[str, Any]:
    path = Path(p.path)
    if not path.is_file():
        raise InvalidOperationError(f"profile file is missing on disk: {p.path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise InvalidOperationError(f"profile '{p.name}' is not readable JSON: {exc}") from exc
    return data if isinstance(data, dict) else {}


def _rows(kind: str, p: SlicerProfile, data: dict[str, Any], note: str | None = None) -> list[dict[str, Any]]:
    rows = []
    for key, label in REVIEW_KEYS[kind]:
        present = key in data
        rows.append({"profile_id": p.id, "profile_name": p.name, "kind": kind, "key": key, "label": label,
                     "value": _display(data.get(key)), "verdict": "ok" if present else "missing",
                     "message": None if present else "not in this profile file (the slicer's own default applies)", "editable": True})
    return rows


def _set(rows: list[dict[str, Any]], key: str, verdict: str, message: str) -> None:
    for r in rows:
        if r["key"] == key and r["verdict"] != "missing":
            r["verdict"], r["message"] = verdict, message
            return


def review(s: Session, *, slicer: str, printer: Printer | None, machine: SlicerProfile | None, process: SlicerProfile | None,
           slots: list[dict[str, Any]], filaments: dict[int, Filament]) -> dict[str, Any]:
    """slots: [{name, extruder, filament_id|None, filament_profile_id|None}] in extruder order."""
    sections: list[dict[str, Any]] = []
    flags: list[str] = []

    def add_flag(msg: str) -> None:
        flags.append(msg)

    # ---- machine
    if machine is None:
        sections.append({"title": "Machine profile", "rows": [], "note": "No machine profile chosen: the slicer uses its own defaults, so time and "
                                                                           "filament numbers may not match your printer."})
        add_flag("no machine profile chosen")
    else:
        d = load_profile_json(machine)
        rows = _rows("machine", machine, d)
        noz = _num(d.get("nozzle_diameter"))
        if printer is not None and printer.nozzle_diameter_mm and noz is not None and abs(noz - printer.nozzle_diameter_mm) > 0.001:
            _set(rows, "nozzle_diameter", "check", f"profile says {noz:g} mm but printer '{printer.name}' in Forge has a {printer.nozzle_diameter_mm:g} mm nozzle")
            add_flag("nozzle diameter differs from the printer")
        bed = _bed(d.get("printable_area"))
        if printer is not None and bed and printer.build_volume_x and printer.build_volume_y:
            if abs(bed[0] - printer.build_volume_x) > 2 or abs(bed[1] - printer.build_volume_y) > 2:
                _set(rows, "printable_area", "check", f"profile bed is {bed[0]:g} x {bed[1]:g} mm, printer '{printer.name}' has "
                                                      f"{printer.build_volume_x:g} x {printer.build_volume_y:g} mm")
                add_flag("bed size differs from the printer")
        pm = str(_first(d.get("printer_model")) or "").strip().lower()
        if printer is not None and pm and printer.model:
            pmodel = printer.model.strip().lower()
            if pm not in pmodel and pmodel not in pm:
                _set(rows, "printer_model", "check", f"profile is for '{_first(d.get('printer_model'))}', printer in Forge is '{printer.model}'")
                add_flag("machine profile looks like a different printer model")
        sections.append({"title": f"Machine: {machine.name}", "rows": rows})

    # ---- process
    if process is None:
        sections.append({"title": "Process profile", "rows": [], "note": "No process profile chosen: the slicer uses its own defaults (layer height, infill, walls)."})
        add_flag("no process profile chosen")
    else:
        d = load_profile_json(process)
        rows = _rows("process", process, d)
        lh = _num(d.get("layer_height"))
        noz_p = _num(machine and load_profile_json(machine).get("nozzle_diameter")) or (printer.nozzle_diameter_mm if printer else None)
        if lh is not None and noz_p and lh > 0.8 * noz_p:
            _set(rows, "layer_height", "check", f"{lh:g} mm is over 80% of the {noz_p:g} mm nozzle; slicers normally refuse or distort this")
            add_flag("layer height is large for the nozzle")
        dens = _num(d.get("sparse_infill_density"))
        if dens is not None and dens >= 100:
            _set(rows, "sparse_infill_density", "check", "100% infill makes the part solid: slow and heavy on filament")
            add_flag("infill is 100%")
        wl = _num(d.get("wall_loops"))
        if wl is not None and wl < 2:
            _set(rows, "wall_loops", "check", "a single wall is fragile")
            add_flag("only one wall")
        if str(_first(d.get("enable_support"))) in ("1", "true"):
            _set(rows, "enable_support", "check", "supports are on: their filament is part of the slicer's total, check the product really needs them")
        if len(slots) > 1 and "enable_prime_tower" in d and str(_first(d.get("enable_prime_tower"))) in ("0", "false"):
            _set(rows, "enable_prime_tower", "check", f"{len(slots)} colours but the prime tower is off; colour changes will bleed into the part")
            add_flag("multi-colour print without a prime tower")
        sections.append({"title": f"Process: {process.name}", "rows": rows})

    # ---- filaments (one per colour slot, extruder order)
    for sl in slots:
        title = f"Slot {sl['extruder']}: {sl['name']}"
        fid, pid = sl.get("filament_id"), sl.get("filament_profile_id")
        lib = filaments.get(fid) if fid else None
        prof = s.get(SlicerProfile, pid) if pid else None
        if prof is None:
            msg = ("no filament in Forge for this slot, so the slicer's default filament is used" if lib is None else
                   f"'{lib.name}' has no registered slicer profile, so the slicer's default filament is used for this slot")
            sections.append({"title": title, "rows": [], "note": msg})
            add_flag(f"slot {sl['extruder']} ({sl['name']}) has no filament profile")
            continue
        d = load_profile_json(prof)
        rows = _rows("filament", prof, d)
        if lib is not None:
            dens = _num(d.get("filament_density"))
            if dens is not None and lib.density_g_cm3 and abs(dens - lib.density_g_cm3) / lib.density_g_cm3 > 0.05:
                _set(rows, "filament_density", "check", f"profile density {dens:g} differs from '{lib.name}' in your library ({lib.density_g_cm3:g}); "
                                                        f"grams and cost depend on it")
                add_flag(f"slot {sl['extruder']}: profile density differs from the library")
            ft = str(_first(d.get("filament_type")) or "").strip().upper()
            if ft and lib.material_type and ft != lib.material_type.strip().upper():
                _set(rows, "filament_type", "check", f"profile is {ft} but '{lib.name}' is {lib.material_type}")
                add_flag(f"slot {sl['extruder']}: profile material differs from the library")
        sections.append({"title": f"{title} ({prof.name})", "rows": rows})

    n_check = sum(1 for sec in sections for r in sec["rows"] if r["verdict"] == "check")
    return {"slicer": slicer, "sections": sections, "flags": flags, "checks": n_check,
            "note": "Verdicts compare the profile files with the printer and filaments saved in Forge. They are prompts to look, not errors; "
                    "Forge never changes a registered profile, an edit makes a copy."}


# ------------------------------------------------------------------------------------------------ edits (copy-on-write)

def create_override(s: Session, cfg: AppConfig, profile_id: int, changes: dict[str, Any], name: str | None, actor: str = "local") -> SlicerProfile:
    p = s.get(SlicerProfile, profile_id)
    if p is None:
        raise NotFoundError("profile not found")
    if not changes:
        raise InvalidOperationError("no changes given")
    data = load_profile_json(p)
    allowed = {k for k, _l in REVIEW_KEYS.get(p.kind, [])}
    new = dict(data)
    diff: dict[str, Any] = {}
    for key, val in changes.items():
        if key not in allowed and key not in data:
            raise InvalidOperationError(f"'{key}' is not a setting Forge edits and it is not in this profile")
        if isinstance(val, (dict, list)) or val is None:
            raise InvalidOperationError(f"'{key}': give a single value")
        text = ("1" if val else "0") if isinstance(val, bool) else str(val).strip()
        if not text:
            raise InvalidOperationError(f"'{key}': value is empty")
        old = data.get(key)
        new[key] = [text] * len(old) if isinstance(old, list) and old else text
        diff[key] = {"from": _display(old), "to": _display(new[key])}
    label = (name or f"{p.name} (Forge edit)").strip()
    if "name" in data:
        new["name"] = label
    out_dir = cfg.data_dir / "profile_overrides"
    out_dir.mkdir(parents=True, exist_ok=True)
    body = json.dumps(new, indent=4, sort_keys=False)
    import hashlib
    out = out_dir / f"{re.sub(r'[^A-Za-z0-9._-]+', '_', Path(p.path).stem)}.forge-{hashlib.sha256(body.encode()).hexdigest()[:8]}.json"
    out.write_text(body, encoding="utf-8")
    row = slicing.register_profile(s, slicer=p.slicer, kind=p.kind, name=label, path=str(out),
                                   note=f"Forge copy of profile #{p.id} '{p.name}'. Changed: " + "; ".join(f"{k} {v['from']} -> {v['to']}" for k, v in diff.items()),
                                   actor=actor)
    record_audit(s, actor_type="user", actor_id=actor, action="assisted.profile_override", resource_type="slicer_profile", resource_id=row.id,
                 operation={"source_profile_id": p.id, "changes": diff})
    return row