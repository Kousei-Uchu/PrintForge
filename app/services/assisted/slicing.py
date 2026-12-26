"""Assisted slicing and costing (milestone 3, slice 2).

Flow: product model (file + objects + quantities) + colour slots  ->  one plate  ->  one slice  ->  statistics per colour slot  ->  cost per
variant. A variant that only changes colours reuses the slice: its filaments come from the variant's colour map (placeholder defaults for an
unfilled slot) and the grams are rescaled by density when the material differs (cost model D31), always labelled as an estimate.

Decisions are in DECISIONS D37. In short: everything in the product is printed unless the request excludes objects; one plate only; the plate
is a generated 3MF in Forge's data folder; assembly/joints are slice 3.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import AppConfig
from app.core.exceptions import InvalidOperationError, NotFoundError
from app.models.asset import Asset
from app.models.audit_log import record_audit
from app.models.product import Product, Variant
from app.models.product_model import ColourSlot, ProductModel, VariantColourMap, VariantPaintMap
from app.models.production import Filament, PrintStatistics, Printer, ProductionCost
from app.models.slicing import SLICERS, SliceJob, SlicerProfile
from app.services.asset_indexer.formats import FormatRegistry
from app.services.assisted import geometry, plate, review
from app.services.assisted.service import _model
from app.services.environment import detect_slicers
from app.services.production.service import calculate_for_statistics, cost_dict
from app.services.slicing import engine as engine_mod
from app.services.slicing import native
from app.services.slicing import service as slicing
from app.services.asset_indexer.metadata import classify_application
from app.services.vision.images import open_asset

LOOSE_BASE = 1_000_000          # plate item ids of loose parts: LOOSE_BASE + object_id * 1000 + part_id (never collide with file object ids)
IMPLICIT_ALL = "All objects (no colour slots defined)"
IMPLICIT_REST = "Objects not in any colour slot"


# ---------------------------------------------------------------------------------------------------- slots

def _need_model(s: Session, product_id: int) -> ProductModel:
    if s.get(Product, product_id) is None:
        raise NotFoundError("product not found")
    m = _model(s, product_id)
    if m is None:
        raise InvalidOperationError("save the product's model (file + objects) first")
    return m


def resolve_slots(s: Session, m: ProductModel, variant_id: int | None, exclude: set[int]) -> tuple[list[dict[str, Any]], list[str]]:
    """The extruder numbering for a slice: one entry per colour slot that has objects in this slice (sort order = extruder 1, 2, ...),
    plus an implicit entry for objects that are in no slot. Filament = the variant's mapping, else the slot's placeholder, else none."""
    warnings: list[str] = []
    objs = [o["object_id"] for o in (m.objects_json or []) if o["object_id"] not in exclude]
    if not objs:
        raise InvalidOperationError("every object is excluded; nothing to slice")
    slots = list(s.scalars(select(ColourSlot).where(ColourSlot.product_model_id == m.id).order_by(ColourSlot.sort_order, ColourSlot.id)))
    var_map: dict[int, int | None] = {}
    if variant_id is not None:
        v = s.get(Variant, variant_id)
        if v is None or v.product_id != m.product_id:
            raise NotFoundError("variant not found on this product")
        var_map = {x.colour_slot_id: x.filament_id for x in s.scalars(select(VariantColourMap).where(
            VariantColourMap.variant_id == variant_id, VariantColourMap.colour_slot_id.in_([sl.id for sl in slots] or [0])))}
    assigned: dict[int, int] = {}
    groups: list[dict[str, Any]] = []
    for sl in slots:
        mine = []
        for oid in sl.object_ids_json or []:
            if oid not in objs:
                continue
            if oid in assigned:
                warnings.append(f"object {oid} is in colour slots '{slots[assigned[oid]].name}' and '{sl.name}'; it is printed in the first")
                continue
            assigned[oid] = slots.index(sl)
            mine.append(oid)
        if not mine:
            continue
        fid, src = var_map.get(sl.id), "variant"
        if fid is None:
            fid, src = sl.placeholder_filament_id, "placeholder"
        if fid is None:
            src = "none"
        groups.append({"colour_slot_id": sl.id, "name": sl.name, "object_ids": mine, "filament_id": fid, "filament_source": src,
                       "unfilled": var_map.get(sl.id) is None})
    rest = [o for o in objs if o not in assigned]
    if rest:
        if slots:
            warnings.append(f"object(s) {rest} are in no colour slot; they print as their own extra colour with no filament known")
        groups.append({"colour_slot_id": None, "name": IMPLICIT_REST if slots else IMPLICIT_ALL, "object_ids": rest, "filament_id": None,
                       "filament_source": "none", "unfilled": True})
    for i, g in enumerate(groups, 1):
        g["extruder"] = i
    return groups, warnings


def fingerprint(s: Session, m: ProductModel, exclude: set[int]) -> str:
    """Changes when the file, the chosen objects/quantities, which objects are in which colour slot, or the exclusions change; not when
    only filaments change (colours do not alter the geometry)."""
    slots = s.scalars(select(ColourSlot).where(ColourSlot.product_model_id == m.id).order_by(ColourSlot.id)).all()
    blob = {"sha": m.asset_sha256, "objects": sorted((o["object_id"], o["quantity"], o.get("loose_parts") or [], sorted((o.get("loose_orient") or {}).items())) for o in (m.objects_json or [])),
            "slots": [(sl.id, sorted(sl.object_ids_json or [])) for sl in slots], "exclude": sorted(exclude)}
    return hashlib.sha256(json.dumps(blob, sort_keys=True).encode()).hexdigest()


# ---------------------------------------------------------------------------------------------------- plate + plan

def paint_map_of(s: Session, variant_id: int | None) -> dict[int, int | None]:
    if variant_id is None:
        return {}
    return {x.paint_filament: x.filament_id for x in s.scalars(select(VariantPaintMap).where(VariantPaintMap.variant_id == variant_id))}


def _apply_paint_slots(groups: list[dict[str, Any]], carried: list[int], paint_codes: dict[int, list[str | None]],
                       info: dict[str, Any], paint_map: dict[int, int | None] | None = None) -> tuple[list[dict[str, Any]], list[str]]:
    """Painted objects whose paint is carried make the project's filaments the first extruders: extruder N = the file's filament N (that is what
    the paint codes mean). Those objects leave their colour slot (their colours come from the paint), the project-filament slots come first
    (no filament known: the owner cannot map them per variant yet) and the remaining colour slots follow after them. DECISIONS D43."""
    if not carried:
        return groups, []
    notes: list[str] = []
    proj = (info.get("project") or {}).get("filaments") or []
    simple = [geometry.paint_extruder(c) for oid in carried for c in set(x for x in paint_codes[oid] if x)]
    f_n = max([len(proj)] + [e for e in simple if e])
    if not proj:
        notes.append("the file has no project filament list; the number of painted filaments was taken from the simple paint codes, and subdivided "
                     "codes might use a higher filament number than that")
    moved = []
    rest: list[dict[str, Any]] = []
    for g in groups:
        keep = [o for o in g["object_ids"] if o not in carried]
        moved += [(o, g["name"]) for o in g["object_ids"] if o in carried]
        if keep:
            rest.append({**g, "object_ids": keep})
    if moved:
        notes.append("painted object(s) " + ", ".join(f"{o} (was in colour slot '{n}')" for o, n in moved)
                     + " take their colours from the file's paint, so they left their colour slot for this slice")
    pg = []
    for n in range(1, f_n + 1):
        fi = proj[n - 1] if n - 1 < len(proj) else {}
        label = " ".join(x for x in (fi.get("type"), fi.get("colour")) if x)
        fid = (paint_map or {}).get(n)
        pg.append({"colour_slot_id": None, "name": f"Project filament {n}" + (f" ({label})" if label else ""), "object_ids": [], "paint_filament": n,
                   "filament_id": fid, "filament_source": "variant" if fid else "none", "unfilled": fid is None, "extruder": n})
    for i, g in enumerate(rest, f_n + 1):
        g["extruder"] = i
    notes.append(f"PAINTED COLOURS ARE CARRIED into the generated plate as the file's own per-triangle paint (extruders 1-{f_n} = the file's filaments 1-{f_n}). "
                 "UNVERIFIED against a real Orca/Bambu run: check the slicer reports the same number of filaments and plausible per-colour grams. "
                 "Project-filament slots take the reference variant's paint-colour mapping (DECISIONS D44); any not mapped are costed at the fallback price/density")
    return pg + rest, notes


def _file_groups(obj_ids: list[int], carried: list[int], paint_codes: dict[int, list[str | None]], info: dict[str, Any],
                 own: dict[int, int], paint_map: dict[int, int | None], warnings: list[str]) -> tuple[list[dict[str, Any]], list[str]]:
    """The colour slots ARE the filaments the model file lists (D66): filament N of the file is slot N. Painted objects take their colours from
    the file's paint (extruder N = filament N, as in D43); every other object prints in its own default filament from the file. Nothing is
    defined by hand. Filament = the variant's mapping for that file filament (a library filament, or the hidden placeholder made from the
    file's own colour); none when the variant has not chosen yet."""
    proj = (info.get("project") or {}).get("filaments") or []
    n_proj = max(len(proj), 1)
    want: dict[int, int] = {}
    for oid in obj_ids:
        if oid in carried:
            continue
        e = own.get(oid)
        if e and e <= n_proj:
            want[oid] = e
        else:
            want[oid] = 1
            if e:
                warnings.append(f"object {oid} says its default filament is {e}, but the file lists only {n_proj} filament(s); it was put in filament 1")

    def label(n: int) -> str:
        fi = proj[n - 1] if n - 1 < len(proj) else {}
        return " ".join(x for x in (fi.get("type"), fi.get("colour")) if x)

    if carried:
        groups, notes = _apply_paint_slots([], carried, paint_codes, info, paint_map)
        for oid, n in want.items():
            tgt = next((g for g in groups if g.get("paint_filament") == n), None)
            if tgt is not None:
                tgt["object_ids"].append(oid)
        for g in groups:
            g["name"] = g["name"].replace("Project filament", "Filament")
        return groups, notes
    groups = []
    for i, n in enumerate(sorted(set(want.values())), 1):
        fid = paint_map.get(n)
        groups.append({"colour_slot_id": None, "name": f"Filament {n}" + (f" ({label(n)})" if label(n) else ""),
                       "object_ids": sorted(o for o, k in want.items() if k == n), "paint_filament": n, "filament_id": fid,
                       "filament_source": "variant" if fid else "none", "unfilled": fid is None, "extruder": i})
    return groups, []


_UP_WORDS = {"file": "as in the file", "z-": "flipped over", "x+": "on its side (X up)", "x-": "on its side (X down)", "y+": "on its side (Y up)", "y-": "on its side (Y down)"}


def _bbox_overlap(a: Any, b: Any) -> float:
    """Volume of the intersection of the two triangle sets' bounding boxes (0 if they do not touch)."""
    alo, ahi = a.reshape(-1, 3).min(axis=0), a.reshape(-1, 3).max(axis=0)
    blo, bhi = b.reshape(-1, 3).min(axis=0), b.reshape(-1, 3).max(axis=0)
    d = np.minimum(ahi, bhi) - np.maximum(alo, blo)
    return float(np.prod(d)) if bool((d > 0).all()) else 0.0


def _file_settings(info: dict[str, Any], items: list[Any]) -> dict[str, Any]:
    """What the 3MF itself says about printing (0.45.0). `raw` is carried into the plate so the slicer uses it, unless the plate uses more colour slots
    than the file lists filaments (then the file's filament arrays would be too short and the slicer could refuse or misassign)."""
    raw, proj = info.get("project_settings_raw"), info.get("project") or {}
    out: dict[str, Any] = {"present": bool(raw), "used": False, "raw": None, "printer": proj.get("printer_settings_id") or proj.get("printer_model"),
                           "process": proj.get("process"), "layer_height": proj.get("layer_height"), "skipped_reason": None}
    if not raw:
        return out
    listed, needed = len(proj.get("filaments") or []), max((it.extruder for it in items), default=1)
    if listed and needed > listed:
        out["skipped_reason"] = (f"the file's own print settings list {listed} filament(s) but this plate uses {needed} colour slots, so they were not used "
                                 "(choose a machine and process profile instead)")
        return out
    out["used"], out["raw"] = True, raw
    return out


def _prepare(s: Session, cfg: AppConfig, registry: FormatRegistry, product_id: int, printer: Printer | None, variant_id: int | None,
             exclude: set[int]) -> dict[str, Any]:
    m = _need_model(s, product_id)
    a = s.get(Asset, m.asset_id) if m.asset_id else None
    if a is None:
        raise InvalidOperationError("the model's file is no longer in the library; choose the file again")
    if a.availability_status != "available":
        raise InvalidOperationError(f"{a.filename} is {a.availability_status}; scan again or choose another file")
    if m.asset_sha256 and a.sha256 and m.asset_sha256 != a.sha256:
        raise InvalidOperationError("the file has changed since the objects were chosen; open the product model and check them again")
    groups, warnings = resolve_slots(s, m, variant_id, exclude)
    stream = None
    try:
        stream, size = open_asset(cfg, registry, a)
        parts_info: dict[int, list[dict[str, Any]]] = {}
        paint_codes: dict[int, list[str | None]] = {}
        info: dict[str, Any] = {}
        file_kind, objs, placements, w = geometry.load_objects(stream, (a.extension or "").lstrip("."), size, parts_out=parts_info,
                                                           paint_out=paint_codes, info_out=info)
    except geometry.SceneError as exc:
        raise InvalidOperationError(str(exc)) from exc
    except OSError as exc:
        raise InvalidOperationError(f"cannot read {a.filename}: {exc}") from exc
    finally:
        if stream is not None:
            stream.close()
    warnings.extend(w)
    first: dict[int, Any] = {}
    for oid, _iid, _plate, mat in placements:
        first.setdefault(oid, mat)
    slice_oids = sorted(g_oid for g in groups for g_oid in g["object_ids"])
    painted = [(oid, sum(sum(r["painted"].values()) for r in parts_info.get(oid, []))) for oid in slice_oids]
    painted = [(oid, n) for oid, n in painted if n]
    carried = [oid for oid, _n in painted if oid in paint_codes and not plate.is_mirror(first.get(oid))
               and sum(1 for c in paint_codes[oid] if c) == sum(sum(r["painted"].values()) for r in parts_info.get(oid, []))]
    not_carried = [(oid, n) for oid, n in painted if oid not in carried]
    if not_carried:
        warnings.insert(0, "PAINTED COLOURS ARE NOT CARRIED FOR: " + ", ".join(f"object {oid} ({n} painted triangles)" for oid, n in not_carried)
                        + ". Those objects are mirrored (or only partly readable), so their paint would point at the wrong triangle corners; they print in "
                          "their colour slot's filament and per-colour usage will not match the painted colours (DECISIONS D38, D43)")
    if any(g.get("colour_slot_id") for g in groups):
        # old hand-made colour slots still saved on this product keep working as before (see the notice in the Assisted page)
        groups, paint_note = _apply_paint_slots(groups, carried, paint_codes, info, paint_map_of(s, variant_id))
    else:
        groups, paint_note = _file_groups(slice_oids, carried, paint_codes, info, dict(info.get("object_extruder") or {}),
                                          paint_map_of(s, variant_id), warnings)
    warnings.extend(paint_note)
    qty = {o["object_id"]: o["quantity"] for o in (m.objects_json or [])}
    ext_of = {oid: g["extruder"] for g in groups for oid in g["object_ids"]}
    n_proj = max(len(((info.get("project") or {}).get("filaments")) or []), 1)
    own = info.get("object_extruder") or {}
    for oid in carried:
        # Unpainted triangles of a painted object print in that object's own default filament. A real Bambu Studio 02.09 slice of the Busy
        # Bobcat confirmed this: every object there has extruder 3 and the slicer used the third filament for the unpainted surface (D46).
        # An object with no stated extruder gets filament 1, the slicer's default (still unconfirmed for that case).
        e = own.get(oid)
        if e and e <= n_proj:
            ext_of[oid] = e
        else:
            ext_of[oid] = 1
            if e:
                warnings.append(f"object {oid} says its default filament is {e}, but the file lists only {n_proj} filament(s); its unpainted surface was put in filament 1")
    if own and carried:
        warnings.append("unpainted surface of painted object(s) prints in the object's own default filament from the file: "
                        + ", ".join(f"object {o} = filament {ext_of[o]}" for o in carried) + " (confirmed against a real Bambu Studio slice, DECISIONS D46)")
    if info.get("part_extruder_differs"):
        bad = [o for o in info["part_extruder_differs"] if o in carried]
        if bad:
            warnings.append("object(s) " + ", ".join(str(o) for o in bad) + " have parts whose own filament differs from the object's; the plate gives one default per "
                            "object, so those parts' unpainted surface may print in a different filament than in your project")
    items = []
    loose_report: list[dict[str, Any]] = []
    neg_report: list[dict[str, Any]] = []
    loose = {o["object_id"]: o.get("loose_parts") for o in (m.objects_json or [])}
    orient_of = {o["object_id"]: o.get("loose_orient") or {} for o in (m.objects_json or [])}
    for oid, ext in sorted(ext_of.items()):
        if oid not in objs:
            raise InvalidOperationError(f"object {oid} is no longer readable in {a.filename}")
        name, tris, _n = objs[oid]
        paint = paint_codes.get(oid) if oid in carried else None
        wanted = loose.get(oid) or []
        recs = {r["part_id"]: r for r in parts_info.get(oid, []) if not r.get("ignored") and r.get("count")}
        negs = [(r.get("name") or f"hole {r['part_id']}", r["negative_tris"]) for r in parts_info.get(oid, []) if r.get("negative_tris") is not None]
        take = [p for p in wanted if p in recs]
        for p in wanted:
            if p not in recs:
                warnings.append(f"object {oid}: part {p} is marked printed loose but is not a printable part of the file any more; ignored")
        if not take or len(take) == len(recs):
            if take:
                warnings.append(f"object {oid}: every part is marked printed loose; printing it as one assembled piece instead")
            items.append(plate.make_item(oid, name, ext, tris, first.get(oid), qty.get(oid, 1), paint, negs or None))
            neg_report.extend({"object_id": oid, "name": n} for n, _t in negs)
            continue
        mask = np.zeros(len(tris), dtype=bool)
        for p in take:
            mask[recs[p]["start"]:recs[p]["start"] + recs[p]["count"]] = True
        pieces = [(None, tris[~mask])] + [(p, tris[recs[p]["start"]:recs[p]["start"] + recs[p]["count"]]) for p in take]
        mine: dict[Any, list[tuple[str, Any]]] = {k: [] for k, _t in pieces}
        for n, nt in negs:           # a hole goes with the piece whose bounding box it overlaps most
            best, best_v = None, 0.0
            for k, pt in pieces:
                v = _bbox_overlap(nt, pt)
                if v > best_v:
                    best, best_v = k, v
            if best_v > 0:
                mine[best].append((n, nt))
                neg_report.append({"object_id": oid, "name": n})
            else:
                warnings.append(f"object {oid}: hole '{n}' overlaps none of the printed pieces and was left out")
        items.append(plate.make_item(oid, name, ext, tris[~mask], first.get(oid), qty.get(oid, 1),
                                     [c for c, k in zip(paint, mask) if not k] if paint is not None else None, mine[None] or None))
        for p in take:
            sel = np.zeros(len(tris), dtype=bool)
            sel[recs[p]["start"]:recs[p]["start"] + recs[p]["count"]] = True
            pname = recs[p].get("name") or f"part {p}"
            up = (orient_of.get(oid) or {}).get(str(p), "file")
            if up not in plate.UPS:
                warnings.append(f"object {oid}: '{pname}' has an unknown print orientation {up!r}; using the file's")
                up = "file"
            if up == "auto":
                up, over, contact = plate.choose_up(tris[sel], first.get(oid))
            else:
                over, contact = plate.overhang_area(plate.orient_many(tris[sel], first.get(oid), [])[0] @ plate._ROT[up].T)
            base4 = np.eye(4) if first.get(oid) is None else np.asarray(first.get(oid), dtype=np.float64).reshape(4, 4)
            items.append(plate.make_item(LOOSE_BASE + oid * 1000 + p, f"{name} - {pname} (loose)", ext, tris[sel], plate.rotation_for_up(up) @ base4, qty.get(oid, 1),
                                         [c for c, k in zip(paint, sel) if k] if paint is not None else None, mine[p] or None))
            loose_report.append({"object_id": oid, "part_id": p, "name": pname, "orientation": up, "overhang_mm2": round(over, 1), "bed_contact_mm2": round(contact, 1)})
    if neg_report:
        warnings.append("negative parts (holes) are written into the plate for the slicer to subtract: " + ", ".join(f"'{r['name']}' of object {r['object_id']}" for r in neg_report)
                        + ". The component layout is copied from a real Bambu Studio project but UNVERIFIED in a slicer; Forge cannot tell whether the hole was cut, so check the slice's weight against your own")
    if loose_report:
        warnings.append("printed loose (snap on / assemble by hand): " + ", ".join(f"{r['name']} of object {r['object_id']}" for r in loose_report)
                        + ". Way up: " + ", ".join(f"{r['name']} {_UP_WORDS[r['orientation']]} ({r['overhang_mm2']} mm2 of overhang)" for r in loose_report)
                        + ". Orientation is only judged by overhang area, not by strength, layer lines or supports; check it in the slicer")
    bed = (printer.build_volume_x, printer.build_volume_y) if printer and printer.build_volume_x and printer.build_volume_y else None
    try:
        lay = plate.layout(items, bed, printer.build_volume_z if printer else None)
    except plate.PlateError as exc:
        raise InvalidOperationError(str(exc)) from exc
    warnings.extend(lay.warnings)
    file_settings = _file_settings(info, items)
    if file_settings["skipped_reason"]:
        warnings.append(file_settings["skipped_reason"])
    return {"model": m, "asset": a, "groups": groups, "items": items, "layout": lay, "warnings": warnings, "loose": loose_report, "holes": neg_report,
            "file_settings": file_settings, "placements": placements, "file_kind": file_kind, "n_proj": len((info.get("project") or {}).get("filaments") or [])}


def _slot_profiles(s: Session, slicer: str, groups: list[dict[str, Any]]) -> tuple[list[SlicerProfile | None], dict[int, Filament]]:
    fils = {f.id: f for f in s.scalars(select(Filament).where(Filament.id.in_([g["filament_id"] for g in groups if g["filament_id"]] or [0])))}
    profs: list[SlicerProfile | None] = []
    for g in groups:
        f = fils.get(g["filament_id"]) if g["filament_id"] else None
        p = s.get(SlicerProfile, f.slicer_profile_id) if f is not None and f.slicer_profile_id else None
        profs.append(p if p is not None and p.slicer == slicer and p.kind == "filament" else None)
    return profs, fils


def _get_profile(s: Session, pid: int | None, kind: str, slicer: str) -> SlicerProfile | None:
    if pid is None:
        return None
    p = s.get(SlicerProfile, pid)
    if p is None:
        raise NotFoundError(f"{kind} profile {pid} not found")
    if p.kind != kind:
        raise InvalidOperationError(f"profile '{p.name}' is a {p.kind} profile, not {kind}")
    if p.slicer != slicer:
        raise InvalidOperationError(f"profile '{p.name}' belongs to {p.slicer}, not {slicer}")
    return p


def resolve_slicer(s: Session, cfg: AppConfig, product_id: int, slicer: str) -> str:
    """"auto" -> the slicer Auto would use first for this product (for features that open one window, such as open-in-slicer); else unchanged."""
    if slicer != engine_mod.AUTO:
        return slicer
    m = _need_model(s, product_id)
    a = s.get(Asset, m.asset_id) if m.asset_id else None
    if a is None:
        raise InvalidOperationError("the model's file is no longer in the library; choose the file again")
    return _choose_engine(cfg, a, None)["primary"]


def _soft_profile(s: Session, pid: int | None, kind: str, slicer: str) -> SlicerProfile | None:
    """Like `_get_profile` but a profile of the other slicer is simply not used (auto mode: each slicer gets its own profiles)."""
    if pid is None:
        return None
    p = s.get(SlicerProfile, pid)
    if p is None:
        raise NotFoundError(f"{kind} profile {pid} not found")
    return p if p.kind == kind and p.slicer == slicer else None


def _check_slicer(cfg: AppConfig, slicer: str) -> dict[str, Any]:
    if slicer not in SLICERS:
        raise InvalidOperationError(f"slicer must be one of {', '.join(SLICERS)}")
    det = detect_slicers(cfg)[slicer]
    if not det["enabled"]:
        raise InvalidOperationError(f"{slicer} is disabled in the configuration")
    if not det["found"]:
        raise InvalidOperationError(f"{slicer} executable was not found. Set slicers.{slicer}.executable in config.yaml")
    return det



# ---------------------------------------------------------------------------------------------------- engine + native copy (0.49.0)

def _origin_of(a: Asset) -> dict[str, Any]:
    """Which app saved the product's file: what the scanner stored, else the Application text of the 3MF itself."""
    meta = a.metadata_json or {}
    if meta.get("origin_app") or meta.get("application"):
        return {"application": meta.get("application"), "origin_app": meta.get("origin_app")}
    if (a.extension or "").lower() == ".3mf" and a.source_type == "file" and a.physical_path and Path(a.physical_path).is_file():
        c = classify_application(native.read_application(a.physical_path))
        return {"application": c["application"], "origin_app": c["origin_app"]}
    return {"application": None, "origin_app": None}


def _choose_engine(cfg: AppConfig, a: Asset, slicer: str | None) -> dict[str, Any]:
    det = detect_slicers(cfg)
    installed = {k for k, v in det.items() if v["found"] and v["enabled"]}
    origin = _origin_of(a)
    try:
        ch = engine_mod.choose(cfg, installed, requested=slicer, origin_app=origin["origin_app"], preferred=a.preferred_slicer)
    except ValueError as exc:
        raise InvalidOperationError(str(exc)) from exc
    if ch["primary"] is None:
        raise InvalidOperationError(ch["reason"] + ". Set slicers.<name>.executable in config.yaml")
    return {**ch, "paths": {k: det[k]["path"] for k in installed}, "origin": origin}


def _native_plan(cfg: AppConfig, prep: dict[str, Any]) -> dict[str, Any]:
    """Can this product be sliced from a copy of its own 3MF? {"ok", "reason", "off", "plates", "warnings"}. Nothing is written."""
    out: dict[str, Any] = {"ok": False, "reason": None, "off": set(), "plates": [], "warnings": []}
    a, m = prep["asset"], prep["model"]
    if not cfg.slicing.use_original_3mf:
        out["reason"] = "Settings: slicing the original 3MF is switched off"
    elif (a.extension or "").lower() != ".3mf" or a.source_type != "file" or not a.physical_path or not Path(a.physical_path).is_file():
        out["reason"] = "the model is not a loose .3mf file"
    elif prep.get("file_kind") != "bambu_orca":
        out["reason"] = "the 3MF was not saved by Bambu Studio / OrcaSlicer, so it has no plates or print settings to keep"
    elif prep.get("loose"):
        out["reason"] = "parts printed loose need a rebuilt plate"
    elif any(g.get("colour_slot_id") for g in prep["groups"]):
        out["reason"] = "hand-made colour slots are saved on this product; they number the filaments differently from the file"
    elif not native.read_plates(a.physical_path):
        out["reason"] = "the 3MF lists no plates"
    else:
        qty = {o["object_id"]: o["quantity"] for o in (m.objects_json or [])}
        keep = {oid for g in prep["groups"] for oid in g["object_ids"]}
        try:
            off, kept, warns = native.plan_off(prep["placements"], qty, keep)
        except native.NativeError as exc:
            out["reason"] = str(exc)
            return out
        plates = sorted(p for p, objs in kept.items() if objs)
        if not plates:
            out["reason"] = "no object of the product sits on a plate in the file"
        else:
            out.update(ok=True, off=off, plates=plates, warnings=warns)
    return out


def _profile_set(s: Session, engine: str, prep: dict[str, Any], machine_id: int | None, process_id: int | None, *, strict: bool, use_native: bool
                 ) -> dict[str, Any]:
    """The profiles handed to one slicer. Machine/process only when the owner chose them (otherwise the file's own settings stand: the process preset
    found in the file). Filaments from the filament entries' registered profiles: for a copy of the file by the file's own filament number, and only
    when every filament of the file is covered (a positional list cannot have holes); for a rebuilt plate in extruder order as before."""
    notes: list[str] = []
    chosen: list[SlicerProfile] = []
    paths: dict[str, Any] = {"machine": None, "process": None, "filaments": []}
    for kind, pid in (("machine", machine_id), ("process", process_id)):
        if pid is None:
            continue
        if strict:
            p = _get_profile(s, pid, kind, engine)
        else:
            p = s.get(SlicerProfile, pid)
            if p is None or p.kind != kind or p.slicer != engine:
                notes.append(f"the chosen {kind} profile belongs to the other slicer, so {engine_mod._LABEL[engine]} used the file's own {kind} settings")
                continue
        chosen.append(p)
        paths[kind] = p.path
    groups = prep["groups"]
    profs, _fils = _slot_profiles(s, engine, groups)
    if use_native:
        by_n = {g.get("paint_filament"): profs[i] for i, g in enumerate(groups) if g.get("paint_filament")}
        n = prep.get("n_proj") or 0
        if n and all(by_n.get(k) is not None for k in range(1, n + 1)):
            fl = [by_n[k] for k in range(1, n + 1)]
        else:
            fl = []
            if any(g["filament_id"] for g in groups):
                notes.append(f"not every filament of the file has a registered {engine_mod._LABEL[engine]} profile, so none were passed and the filament settings saved in the file apply")
    else:
        fl = list(profs) if profs and all(p is not None for p in profs) else []
        if not fl:
            notes.append("not every colour slot's filament has a registered slicer profile: no filament profiles were passed, the slicer's default filament settings applied to every slot")
    chosen += fl
    paths["filaments"] = [p.path for p in fl]
    for p in chosen:
        if not Path(p.path).is_file():
            raise InvalidOperationError(f"profile file is missing on disk: {p.path}")
        if slicing._sha256(Path(p.path)) != p.sha256:
            raise InvalidOperationError(f"profile '{p.name}' changed on disk since it was registered; re-register it")
    return {"paths": paths, "chosen": chosen, "notes": notes}


def plan(s: Session, cfg: AppConfig, registry: FormatRegistry, product_id: int, *, slicer: str, printer_id: int | None,
         machine_profile_id: int | None, process_profile_id: int | None, reference_variant_id: int | None,
         exclude_object_ids: list[int]) -> dict[str, Any]:
    """Everything the owner should look at before slicing: the plate layout, the extruder numbering, what filament each slot uses, the settings
    double-check. Nothing is written."""
    if slicer != engine_mod.AUTO and slicer not in SLICERS:
        raise InvalidOperationError(f"slicer must be one of {', '.join(SLICERS)} or auto")
    printer = s.get(Printer, printer_id) if printer_id else None
    if printer_id and printer is None:
        raise NotFoundError("printer not found")
    exclude = set(exclude_object_ids)
    prep = _prepare(s, cfg, registry, product_id, printer, reference_variant_id, exclude)
    ch = _choose_engine(cfg, prep["asset"], slicer)
    nat = _native_plan(cfg, prep)
    requested = slicer
    slicer = ch["primary"]
    machine = _get_profile(s, machine_profile_id, "machine", slicer) if requested != engine_mod.AUTO else _soft_profile(s, machine_profile_id, "machine", slicer)
    process = _get_profile(s, process_profile_id, "process", slicer) if requested != engine_mod.AUTO else _soft_profile(s, process_profile_id, "process", slicer)
    groups, lay = prep["groups"], prep["layout"]
    profs, fils = _slot_profiles(s, slicer, groups)
    warnings = list(prep["warnings"]) + list(nat["warnings"])
    use_filament_profiles = all(p is not None for p in profs)
    if not use_filament_profiles:
        warnings.append("not every colour slot's filament has a registered slicer profile, so NO filament profiles are passed and the slicer's "
                        "default filament settings apply to every slot (they cannot be passed for only some slots without misaligning them)")
    fs = prep["file_settings"]
    if nat["ok"]:
        fs = {**fs, "used": True}
    if (machine is None or process is None) and not fs["used"]:
        warnings.append("no machine+process profile pair and the file has no print settings of its own: the slicer will use its own defaults, so time "
                        "and filament numbers may not match your real settings")
    rev = review.review(s, slicer=slicer, printer=printer, machine=machine, process=process,
                        slots=[{"name": g["name"], "extruder": g["extruder"], "filament_id": g["filament_id"],
                                "filament_profile_id": profs[i].id if profs[i] else None} for i, g in enumerate(groups)],
                        filaments=fils)
    names = {it.object_id: it.name for it in prep["items"]}
    return {
        "product_id": product_id, "slicer": slicer, "printer": None if printer is None else {"id": printer.id, "name": printer.name},
        "asset": {"id": prep["asset"].id, "filename": prep["asset"].filename},
        "plate": {"bed_mm": list(lay.bed), "bed_assumed": lay.bed_assumed, "pieces": len(lay.placements),
                  "items": [{**p, "name": names[p["object_id"]]} for p in lay.placements], "loose_parts": prep.get("loose", []), "holes": prep.get("holes", [])},
        "slots": [{**g, "filament": None if g["filament_id"] is None else {"id": g["filament_id"], "name": fils[g["filament_id"]].name,
                                                                         "colour_hex": fils[g["filament_id"]].colour_hex,
                                                                         "density_g_cm3": fils[g["filament_id"]].density_g_cm3},
                  "filament_profile": None if profs[i] is None else {"id": profs[i].id, "name": profs[i].name}}
                 for i, g in enumerate(groups)],
        "review": rev, "warnings": warnings, "fingerprint": fingerprint(s, prep["model"], exclude),
        # Never a gate (0.43.0): the slice endpoint does not need a plan, and a plan without a profile pair is only a warning. `using_defaults`
        # says the slicer's own settings will apply; `ready` stays in the answer for older callers and is always true.
        "ready": True, "using_defaults": (machine is None or process is None) and not fs["used"],
        "file_settings": {k: v for k, v in fs.items() if k != "raw"},
        "engine": {"primary": ch["primary"], "fallback": ch["fallback"], "reason": ch["reason"], "owner_choice": ch["owner_choice"],
                   "rule_applies": ch["rule_applies"], "rule": cfg.slicing.switch_rule if ch["rule_applies"] else None,
                   "native": nat["ok"], "native_reason": None if nat["ok"] else nat["reason"], "plates": nat["plates"] if nat["ok"] else [1],
                   "per_plate": cfg.slicing.per_plate},
    }


# ---------------------------------------------------------------------------------------------------- start

def start_slice(s: Session, cfg: AppConfig, registry: FormatRegistry, product_id: int, *, slicer: str, printer_id: int | None,
                machine_profile_id: int | None, process_profile_id: int | None, reference_variant_id: int | None,
                exclude_object_ids: list[int], actor: str = "local") -> SliceJob:
    """Queue a slice job. `slicer` is "orcaslicer", "bambu_studio" (the owner's word: that slicer only) or "auto" (chosen from the file, with a
    back-up and the switch rule, see `slicing.engine`). From 0.49.0 the job slices a COPY OF THE PRODUCT'S OWN 3MF when it can (see `slicing.native`)
    and builds a plate (as before) only when it cannot. The caller commits, then submits the job."""
    if slicer != engine_mod.AUTO:
        _check_slicer(cfg, slicer)
    printer = s.get(Printer, printer_id) if printer_id else None
    if printer_id and printer is None:
        raise NotFoundError("printer not found")
    exclude = set(exclude_object_ids)
    prep = _prepare(s, cfg, registry, product_id, printer, reference_variant_id, exclude)
    m, a, groups, items, lay = prep["model"], prep["asset"], prep["groups"], prep["items"], prep["layout"]
    ch = _choose_engine(cfg, a, slicer)
    primary = ch["primary"]
    nat = _native_plan(cfg, prep)
    notes = list(prep["warnings"]) + list(nat["warnings"])
    notes.append(f"slicer: {ch['reason']}" + (f"; back-up {engine_mod._LABEL[ch['fallback']]}" if ch["fallback"] else ""))

    engines = [primary] + ([ch["fallback"]] if ch["fallback"] else [])
    sets = {e: _profile_set(s, e, prep, machine_profile_id, process_profile_id, strict=(e == primary and slicer != engine_mod.AUTO), use_native=nat["ok"])
            for e in engines}
    for e in engines:
        notes += [f"{engine_mod._LABEL[e]}: {n}" for n in sets[e]["notes"]]
    chosen = sets[primary]["chosen"]
    fs = prep["file_settings"]
    if nat["ok"]:
        notes.append(f"the slicer works on a copy of {a.filename} itself, so the process preset, plates and modified settings saved in it are used as they are"
                     + (" (your machine/process choice, where given, overrides them)" if sets[primary]["paths"]["machine"] or sets[primary]["paths"]["process"] else ""))
    else:
        notes.append(f"a plate was built instead of copying the file: {nat['reason']}")
        if sets[primary]["paths"]["machine"] is None or sets[primary]["paths"]["process"] is None:
            notes.append(f"no machine+process profile chosen: the slicer used the print settings saved inside {a.filename}"
                         + (f" (printer {fs['printer']}, process {fs['process']})" if fs["used"] and (fs["printer"] or fs["process"]) else "")
                         if fs["used"] else
                         "no machine+process profile pair and the file has no print settings of its own: the slicer used its own defaults; the statistics may not match your real settings")

    out_dir = cfg.data_dir / "assisted" / str(product_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    if nat["ok"]:
        import hashlib as _h
        tag = _h.sha256((str(a.sha256) + repr(sorted(nat["off"]))).encode()).hexdigest()[:12]
        path = out_dir / f"native-{tag}" / a.filename
        try:
            info = native.write_copy(a.physical_path, path, off=nat["off"])
            notes += info["warnings"]
            h = _sha_file(path)
            size = path.stat().st_size
            plates_to_run = nat["plates"]
        except native.NativeError as exc:
            nat = {"ok": False, "reason": str(exc), "off": set(), "plates": [], "warnings": []}
            notes.append(f"a plate was built instead of copying the file: {exc}")
    if not nat["ok"]:
        for e in engines:      # a rebuilt plate numbers its filaments in extruder order: recompute the filament lists for it
            sets[e] = _profile_set(s, e, prep, machine_profile_id, process_profile_id, strict=(e == primary and slicer != engine_mod.AUTO), use_native=False)
        chosen = sets[primary]["chosen"]
        data = plate.write_3mf(items, lay, f"{s.get(Product, product_id).title} (Forge plate)", prep["file_settings"]["raw"])
        h = plate.sha256_hex(data)
        path = out_dir / f"plate-{h[:12]}.3mf"
        path.write_bytes(data)
        size, plates_to_run = len(data), [1]

    slots_meta = [{"slot": str(g.get("paint_filament") if nat["ok"] and g.get("paint_filament") else g["extruder"]), "name": g["name"],
                   "colour_slot_id": g["colour_slot_id"], "filament_id": g["filament_id"], "filament_source": g["filament_source"],
                   "object_ids": g["object_ids"], "paint_filament": g.get("paint_filament")} for g in groups]
    assisted = {"product_model_id": m.id, "fingerprint": fingerprint(s, m, exclude), "reference_variant_id": reference_variant_id,
                "excluded_object_ids": sorted(exclude), "source_asset_id": a.id, "source_sha256": a.sha256,
                "plate": {"bed_mm": list(lay.bed), "bed_assumed": lay.bed_assumed, "pieces": len(lay.placements), "items": lay.placements},
                "slots": slots_meta, "native_copy": nat["ok"]}
    plan_ = {"primary": primary, "fallback": ch["fallback"], "rule_applies": ch["rule_applies"], "rule": cfg.slicing.switch_rule, "owner_choice": ch["owner_choice"],
             "reason": ch["reason"], "plates": plates_to_run, "per_plate": cfg.slicing.per_plate, "native": nat["ok"],
             "profiles": {e: sets[e]["paths"] for e in engines}, "executables": {e: ch["paths"][e] for e in engines},
             "orca_fixes": dict(cfg.slicing.orca_auto_value_fixes)}
    job = SliceJob(
        status="queued", asset_id=a.id, product_id=product_id, slicer=primary, plate=0 if (nat["ok"] and not cfg.slicing.per_plate) else plates_to_run[0],
        profile_ids_json=[p.id for p in chosen],
        inputs_json={"executable": ch["paths"][primary], "input_path": str(path), "input_sha256": h, "input_size": size,
                     "profiles": [{"id": p.id, "kind": p.kind, "name": p.name, "path": p.path, "sha256": p.sha256} for p in chosen],
                     "notes": notes, "engine_plan": plan_,
                     "production": {"printer_id": printer.id if printer else None,
                                    "filament_ids": [g["filament_id"] for g in groups if g["filament_id"]],
                                    "slots": slots_meta, "assisted": assisted}})
    s.add(job)
    from app.services.library.usage import touch_opened
    touch_opened(s, prep["asset"].id)
    s.flush()
    record_audit(s, actor_type="user", actor_id=actor, action="assisted.slice_start", resource_type="slice_job", resource_id=job.id,
                 operation={"product_id": product_id, "slicer": slicer, "engine": {"primary": primary, "fallback": ch["fallback"]}, "native_copy": nat["ok"],
                            "printer_id": printer_id, "profile_ids": job.profile_ids_json, "excluded": sorted(exclude), "plate_file": str(path), "plate_sha256": h})
    return job


def _sha_file(path: Path) -> str:
    import hashlib as _h
    d = _h.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            d.update(chunk)
    return d.hexdigest()


# ---------------------------------------------------------------------------------------------------- results

def _assisted_of(inputs: dict[str, Any] | None) -> dict[str, Any] | None:
    return ((inputs or {}).get("production") or {}).get("assisted")


def results(s: Session, product_id: int) -> dict[str, Any]:
    m = _need_model(s, product_id)
    jobs = s.scalars(select(SliceJob).where(SliceJob.product_id == product_id).order_by(SliceJob.id.desc()).limit(40)).all()
    jobs = [j for j in jobs if _assisted_of(j.inputs_json)][:8]
    stats = {st.slice_job_id: st for st in s.scalars(select(PrintStatistics).where(
        PrintStatistics.slice_job_id.in_([j.id for j in jobs] or [0])))}
    out = []
    for j in jobs:
        a = _assisted_of(j.inputs_json) or {}
        st = stats.get(j.id)
        cur = fingerprint(s, m, set(a.get("excluded_object_ids") or []))
        row = {**slicing.job_dict(j), "statistics_id": st.id if st else None, "reference_variant_id": a.get("reference_variant_id"),
               "current": a.get("fingerprint") == cur,
               "stale_reason": None if a.get("fingerprint") == cur else "the file, the chosen objects or the colour slots changed since this slice",
               "plate": a.get("plate"), "slots": a.get("slots")}
        if st is not None:
            row.update(usage=st.filament_usage_json, validation=st.validation_json, layer_count=st.layer_count,
                       total_filament_weight_g=st.total_filament_weight_g)
        out.append(row)
    return {"items": out}


# ---------------------------------------------------------------------------------------------------- variant costs

def variant_costs(s: Session, cfg: AppConfig, product_id: int, statistics_id: int, *, units: int = 1, variant_ids: list[int] | None = None,
                  record: bool = False, actor: str = "local") -> dict[str, Any]:
    """Cost of every (or the chosen) variant from ONE slice. Filaments come from each variant's colour map; an unfilled slot uses the slot's
    placeholder filament, or nothing (fallback spool price, flagged). Grams are rescaled by density when a variant's material differs from the
    sliced one. `record=False` computes without saving anything."""
    m = _need_model(s, product_id)
    st = s.get(PrintStatistics, statistics_id)
    if st is None or st.product_id != product_id:
        raise NotFoundError("statistics record not found for this product")
    asm = (st.configuration_json or {}).get("assisted")
    if not asm:
        raise InvalidOperationError("this statistics record did not come from an assisted slice; its filaments cannot be mapped to colour slots")
    cur = fingerprint(s, m, set(asm.get("excluded_object_ids") or []))
    stale = asm.get("fingerprint") != cur
    variants = list(s.scalars(select(Variant).where(Variant.product_id == product_id).order_by(Variant.position, Variant.id)))
    if variant_ids is not None:
        variants = [v for v in variants if v.id in set(variant_ids)]
    slots = {sl.id: sl for sl in s.scalars(select(ColourSlot).where(ColourSlot.product_model_id == m.id))}
    maps: dict[tuple[int, int], int | None] = {(x.variant_id, x.colour_slot_id): x.filament_id for x in s.scalars(select(VariantColourMap).where(
        VariantColourMap.colour_slot_id.in_(list(slots) or [0])))}
    fil_names = {f.id: f.name for f in s.scalars(select(Filament))}
    paint_maps: dict[tuple[int, int], int | None] = {(x.variant_id, x.paint_filament): x.filament_id for x in s.scalars(select(VariantPaintMap))}
    out = []
    for v in variants:
        slot_f: dict[str, int | None] = {}
        flags: dict[str, list[str]] = {}
        notes: list[str] = []
        unfilled: list[str] = []
        for u in st.filament_usage_json or []:
            sid, key = u.get("colour_slot_id"), str(u["slot"])
            pn = u.get("paint_filament")
            if sid is None and pn:
                fid = paint_maps.get((v.id, pn))
                if fid is None:
                    unfilled.append(f"project filament {pn}")
                    flags[key] = ["unfilled", "no filament known (fallback spool price)"]
                else:
                    slot_f[key] = fid
                    flags[key] = []
                continue
            if sid is None or sid not in slots:
                if sid is not None:
                    notes.append(f"slot '{u.get('colour_slot_name')}' no longer exists; the sliced filament was kept")
                continue
            fid = maps.get((v.id, sid))
            f: list[str] = []
            if fid is None:
                unfilled.append(slots[sid].name)
                f.append("unfilled")
                fid = slots[sid].placeholder_filament_id
                f.append("placeholder filament" if fid is not None else "no filament known (fallback spool price)")
            slot_f[key] = fid
            flags[key] = f
        if unfilled:
            notes.append("UNFILLED colour slot(s): " + ", ".join(unfilled) + " (costed with the placeholder filament, or the fallback spool price if none)")
        if stale:
            notes.append("STALE SLICE: the file, objects or colour slots changed since this slice, so the grams may no longer match the product")
        if not (st.validation_json or {}).get("statistics_verified"):
            notes.append("slicer output fields not yet confirmed against a real install (production.slicer_mapping_confirmed); unverified")
        extra = {"variant_id": v.id, "variant_title": v.title, "assisted_fingerprint": asm.get("fingerprint"), "stale_slice": stale,
                 "unfilled_slots": unfilled}
        if record:
            row = calculate_for_statistics(s, cfg.production, statistics_id, units=units, product_id=product_id, slot_filaments=slot_f,
                                           actor=actor, extra_inputs=extra, extra_notes=notes)
            cd = cost_dict(row, detail=True)
        else:
            with s.begin_nested() as sp:
                row = calculate_for_statistics(s, cfg.production, statistics_id, units=units, product_id=product_id, slot_filaments=slot_f,
                                               actor=actor, extra_inputs=extra, extra_notes=notes)
                cd = cost_dict(row, detail=True)
                sp.rollback()
        by_slot = {p["slot"]: p for p in (cd["inputs"].get("filament_prices_used") or [])}
        rows = []
        for u in st.filament_usage_json or []:
            key = str(u["slot"])
            p = by_slot.get(key, {})
            used_id = slot_f.get(key, u.get("filament_id"))
            rows.append({"slot": key, "colour_slot": u.get("colour_slot_name"), "filament": fil_names.get(used_id) if used_id else None,
                         "sliced_weight_g": u.get("weight_g"), "weight_g": p.get("weight_g"), "price_per_gram": p.get("price_per_gram"),
                         "cost": p.get("cost"), "price_basis": p.get("price_basis"), "flags": flags.get(key, [])})
        cd.pop("inputs", None)
        out.append({"variant_id": v.id, "title": v.title, "sku": v.sku, "cost": cd, "slots": rows, "unfilled": unfilled})
    return {"statistics_id": statistics_id, "units": units, "stale": stale, "recorded": record,
            "time_seconds": st.estimated_time_seconds, "variants": out,
            "label": "Estimated from one slice. Colour variants reuse its grams (density-rescaled where the material differs); it is not a re-slice."}