"""Slice the product's own 3MF, not a rebuilt one (0.49.0, DECISIONS D80).

Until 0.48.0 Forge read the meshes out of the owner's file and wrote a NEW 3MF (`assisted/plate.py`). Everything the owner had set up in the slicer
(process preset, modified settings, plates, paint, support blockers, modifiers, object-level settings) then had to be re-created by hand, and what
was missed made the slicer refuse the plate or crash (Job #2, exit code 0xC0000005). Here the file the owner saved is copied and only the minimum is
changed, so the slicer sees what the owner's slicer saved:

* nothing to change  -> a byte-for-byte copy (`shutil.copy2`);
* objects left out / fewer copies than the file has -> those build items get ``printable="0"`` in `3D/3dmodel.model` (nothing is deleted, so every id
  and the plate layout in `Metadata/model_settings.config` stay valid);
* the copy goes to OrcaSlicer -> Bambu Studio's ``-1`` ("auto") values that Orca refuses are replaced in `Metadata/project_settings.config`
  (`slicing.orca_auto_value_fixes`).

The owner's original is never opened for writing. Which plates exist is read from `Metadata/model_settings.config`.
"""
from __future__ import annotations

import json
import re
import shutil
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

MAIN_MODEL = "3D/3dmodel.model"
MODEL_SETTINGS = "Metadata/model_settings.config"
PROJECT_SETTINGS = "Metadata/project_settings.config"
MAX_REWRITE_BYTES = 1_500 * 1024 * 1024        # the model part is read whole when it must be edited; beyond this Forge builds a plate instead

_ITEM = re.compile(rb"<item\b[^>]*?/?>", re.S)
_OBJ_ATTR = re.compile(rb'\bobjectid="(\d+)"')
_PRINTABLE = re.compile(rb'\bprintable="[^"]*"')
_APP = re.compile(rb'<metadata[^>]*name="Application"[^>]*>([^<]{1,120})<', re.I)


class NativeError(Exception):
    """The file cannot be copied/edited this way (the caller falls back to building a plate and says so)."""


def read_plates(path: str | Path) -> list[dict[str, Any]]:
    """The plates of a Bambu/Orca 3MF: [{"index": plater_id, "name", "instances": [(object_id, instance_id), ...]}]. Empty when the file has none
    (a plain 3MF/STL: there is one implicit plate)."""
    try:
        with zipfile.ZipFile(path) as zf:
            if MODEL_SETTINGS not in zf.namelist():
                return []
            root = ET.fromstring(zf.read(MODEL_SETTINGS))
    except (OSError, zipfile.BadZipFile, ET.ParseError, KeyError):
        return []
    out: list[dict[str, Any]] = []
    for pl in root.iter("plate"):
        meta = {m.get("key"): m.get("value") for m in pl.findall("metadata")}
        try:
            idx = int(meta.get("plater_id") or len(out) + 1)
        except ValueError:
            idx = len(out) + 1
        inst: list[tuple[int, int]] = []
        for mi in pl.findall("model_instance"):
            md = {m.get("key"): m.get("value") for m in mi.findall("metadata")}
            try:
                inst.append((int(md["object_id"]), int(md.get("instance_id") or 0)))
            except (KeyError, ValueError, TypeError):
                continue
        out.append({"index": idx, "name": meta.get("plater_name") or f"Plate {idx}", "instances": inst})
    return out


def read_application(path: str | Path) -> str | None:
    """The text of the 3MF's Application metadata (the app that saved it), from the head of the model part."""
    try:
        with zipfile.ZipFile(path) as zf:
            name = next((n for n in zf.namelist() if n.lower() == MAIN_MODEL.lower()), None)
            if name is None:
                return None
            with zf.open(name) as f:
                head = f.read(16384)
    except (OSError, zipfile.BadZipFile):
        return None
    m = _APP.search(head)
    return m.group(1).decode("utf-8", "replace") if m else None


def plan_off(placements: list[tuple[int, int, int, Any]], quantity: dict[int, int], keep_objects: set[int]
             ) -> tuple[set[tuple[int, int]], dict[int, list[int]], list[str]]:
    """Which build items to switch off so the copy holds what the product wants.

    placements = (object_id, instance_id, plate, matrix) as read by `geometry.load_objects`; quantity = {object_id: copies wanted};
    keep_objects = objects that are printed at all. Returns (off, kept, warnings): `off` = {(object_id, instance_id)} to mark printable="0";
    `kept` = {plate: [object_id, ...]} of what stays on each plate. More copies wanted than the file holds raises NativeError (a built plate is needed).
    """
    per_obj: dict[int, list[tuple[int, int]]] = {}
    for oid, iid, plate, _m in placements:
        per_obj.setdefault(oid, []).append((iid, plate))
    off: set[tuple[int, int]] = set()
    kept: dict[int, list[int]] = {}
    warnings: list[str] = []
    for oid, items in per_obj.items():
        want = quantity.get(oid, len(items)) if oid in keep_objects else 0
        if want > len(items):
            raise NativeError(f"object {oid} is wanted {want} times but the file has {len(items)} copy(ies); a copy needs a built plate")
        for k, (iid, plate) in enumerate(items):
            if k >= want:
                off.add((oid, iid))
            else:
                kept.setdefault(plate, []).append(oid)
        if 0 < want < len(items):
            warnings.append(f"object {oid}: the file has {len(items)} copies, the product wants {want}; the other {len(items) - want} are switched off in the copy")
    return off, kept, warnings


def _switch_off(model: bytes, off: set[tuple[int, int]]) -> tuple[bytes, int]:
    """Set printable="0" on the k-th build item of each object whose (object, k) is in `off`. k counts that object's items in build order."""
    seen: dict[int, int] = {}
    changed = 0

    def repl(m: re.Match[bytes]) -> bytes:
        nonlocal changed
        tag = m.group(0)
        mo = _OBJ_ATTR.search(tag)
        if mo is None:
            return tag
        oid = int(mo.group(1))
        k = seen.get(oid, 0)
        seen[oid] = k + 1
        if (oid, k) not in off:
            return tag
        changed += 1
        if _PRINTABLE.search(tag):
            return _PRINTABLE.sub(b'printable="0"', tag, count=1)
        return tag.replace(b"<item", b'<item printable="0"', 1)

    start = model.find(b"<build")
    if start < 0:
        raise NativeError("the model has no <build> section")
    return model[:start] + _ITEM.sub(repl, model[start:]), changed


def fix_orca_values(settings_text: bytes, fixes: dict[str, str]) -> tuple[bytes, list[str]]:
    """Replace Bambu Studio's "-1" (auto) in the listed keys of project_settings.config with the given value; OrcaSlicer refuses -1 there.
    Both a plain value and a list holding "-1" are handled. Returns (new bytes, keys changed); unreadable settings are returned unchanged."""
    try:
        data = json.loads(settings_text.decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError):
        return settings_text, []
    changed: list[str] = []
    for key, new in fixes.items():
        v = data.get(key)
        if v == "-1":
            data[key] = str(new)
            changed.append(key)
        elif isinstance(v, list) and "-1" in v:
            data[key] = [str(new) if x == "-1" else x for x in v]
            changed.append(key)
    if not changed:
        return settings_text, []
    return json.dumps(data, indent=4, ensure_ascii=False).encode("utf-8"), changed


def write_copy(src: str | Path, dst: str | Path, *, off: set[tuple[int, int]] | None = None, orca_fixes: dict[str, str] | None = None) -> dict[str, Any]:
    """Copy the owner's 3MF to `dst`, changing only what the arguments ask for. Returns {"mode": "byte_copy"|"edited", "switched_off": n,
    "orca_fixes": [keys], "warnings": [...]}. The source is only ever read."""
    src, dst = Path(src), Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    off = off or set()
    result: dict[str, Any] = {"mode": "byte_copy", "switched_off": 0, "orca_fixes": [], "warnings": []}
    need_fix = False
    if orca_fixes:
        try:
            with zipfile.ZipFile(src) as zf:
                if PROJECT_SETTINGS in zf.namelist():
                    need_fix = bool(fix_orca_values(zf.read(PROJECT_SETTINGS), orca_fixes)[1])
        except (OSError, zipfile.BadZipFile) as exc:
            raise NativeError(f"cannot read {src.name}: {exc}") from exc
    if not off and not need_fix:
        shutil.copy2(src, dst)
        return result
    try:
        with zipfile.ZipFile(src) as zin:
            names = {i.filename for i in zin.infolist()}
            if off:
                if MAIN_MODEL not in names:
                    raise NativeError("the 3MF has no 3D/3dmodel.model")
                if zin.getinfo(MAIN_MODEL).file_size > MAX_REWRITE_BYTES:
                    raise NativeError("the model part is too large to edit; a built plate is needed")
            with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
                for info in zin.infolist():
                    if off and info.filename == MAIN_MODEL:
                        data, n = _switch_off(zin.read(info), off)
                        if n != len(off):
                            result["warnings"].append(f"{len(off)} build item(s) were to be switched off but {n} were found in the file")
                        result["switched_off"] = n
                        zout.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)
                    elif need_fix and info.filename == PROJECT_SETTINGS:
                        data, keys = fix_orca_values(zin.read(info), orca_fixes or {})
                        result["orca_fixes"] = keys
                        zout.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)
                    else:
                        with zin.open(info) as fi, zout.open(info, "w", force_zip64=info.file_size > 2**31 - 1) as fo:
                            shutil.copyfileobj(fi, fo, 1024 * 1024)
    except (OSError, zipfile.BadZipFile) as exc:
        raise NativeError(f"could not copy {src.name}: {exc}") from exc
    result["mode"] = "edited"
    return result
