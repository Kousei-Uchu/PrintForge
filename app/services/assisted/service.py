"""Assisted mode, first slice (milestone 3): pick the file for a product, say which objects in it are ONE product, define colour slots
and map each variant's filaments. Joint detection, plates and slicing come in later slices (see ROADMAP.md / DECISIONS D36)."""
from __future__ import annotations

import zipfile
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import AppConfig
from app.core.exceptions import InvalidOperationError, NotFoundError
from app.models.asset import Asset
from app.models.matching import ProductAsset
from app.models.product import Product, Variant
from app.models.product_model import ColourSlot, ProductModel, VariantColourMap, VariantPaintMap
from app.models.production import Filament
from app.services.asset_indexer.formats import FormatRegistry
from app.services.assisted import geometry, grouping
from app.services.plates import project as pj
from app.services.plates import service as plate_service
from app.services.vision.images import open_asset

SUPPORTED = ("3mf", "stl", "obj")


def _ext(a: Asset) -> str:
    return (a.extension or "").lower().lstrip(".")


def _asset_row(a: Asset) -> dict[str, Any]:
    return {"asset_id": a.id, "filename": a.filename, "virtual_path": a.virtual_path, "extension": _ext(a), "size": a.file_size,
            "available": a.availability_status == "available", "supported": _ext(a) in SUPPORTED}


# ---------------------------------------------------------------------------------------------------- file picker

def suggestions(s: Session, product_id: int, limit: int = 10) -> list[dict[str, Any]]:
    """The product's best candidate files from the existing matching results (confirmed first, then by score). Rejected links never show.
    Identical files (same hash) are listed once."""
    if s.get(Product, product_id) is None:
        raise NotFoundError("product not found")
    rows = s.execute(select(ProductAsset, Asset).join(Asset, Asset.id == ProductAsset.asset_id)
                     .where(ProductAsset.product_id == product_id, ProductAsset.status != "rejected")).all()
    rows.sort(key=lambda r: (r[0].status != "confirmed", -(r[0].match_score or 0.0), r[1].id))
    out, seen = [], set()
    for link, a in rows:
        key = a.sha256 or f"id:{a.id}"
        if key in seen:
            continue
        seen.add(key)
        out.append({**_asset_row(a), "status": link.status, "score": link.match_score, "link_id": link.id})
        if len(out) >= limit:
            break
    return out


# ---------------------------------------------------------------------------------------------------- scene

def scene(s: Session, cfg: AppConfig, registry: FormatRegistry, asset_id: int) -> dict[str, Any]:
    a = s.get(Asset, asset_id)
    if a is None:
        raise NotFoundError("asset not found")
    if _ext(a) not in SUPPORTED:
        raise InvalidOperationError(f".{_ext(a) or '?'} files cannot be shown (3MF, STL and OBJ only)")
    if a.availability_status != "available":
        raise InvalidOperationError(f"{a.filename} is {a.availability_status}; scan again or pick another file")
    stream = None
    try:
        stream, size = open_asset(cfg, registry, a)
        sc = geometry.read_scene(stream, _ext(a), size)
    except geometry.SceneError as exc:
        raise InvalidOperationError(str(exc)) from exc
    except OSError as exc:
        raise InvalidOperationError(f"cannot read {a.filename}: {exc}") from exc
    finally:
        if stream is not None:
            stream.close()
    sc["asset"] = _asset_row(a) | {"sha256": a.sha256}
    sc["grouping"] = grouping.group_scene(sc)
    return sc


_MESH_CACHE: dict[tuple, bytes] = {}      # the last two packed viewer meshes (about 30 MB each for a big painted file)


def render_meshes(s: Session, cfg: AppConfig, registry: FormatRegistry, asset_id: int, object_ids: list[int]) -> bytes:
    """Full-detail meshes (with paint) of the listed objects for the real viewer (D68). Read only."""
    a = s.get(Asset, asset_id)
    if a is None:
        raise NotFoundError("asset not found")
    if _ext(a) not in SUPPORTED or a.availability_status != "available":
        raise InvalidOperationError("this file cannot be shown")
    key = (a.id, a.sha256, tuple(object_ids[:64]))
    if key in _MESH_CACHE:
        return _MESH_CACHE[key]
    stream = None
    try:
        stream, size = open_asset(cfg, registry, a)
        meshes = geometry.render_meshes(stream, _ext(a), size, object_ids[:64])
    except geometry.SceneError as exc:
        raise InvalidOperationError(str(exc)) from exc
    except OSError as exc:
        raise InvalidOperationError(f"cannot read {a.filename}: {exc}") from exc
    finally:
        if stream is not None:
            stream.close()
    blob = geometry.pack_meshes(meshes)
    _MESH_CACHE[key] = blob
    while len(_MESH_CACHE) > 2:
        _MESH_CACHE.pop(next(iter(_MESH_CACHE)))
    return blob


# ---------------------------------------------------------------------------------------------------- product model

def _model(s: Session, product_id: int) -> ProductModel | None:
    return s.scalar(select(ProductModel).where(ProductModel.product_id == product_id))


def _clean_objects(raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: dict[int, int] = {}
    loose: dict[int, list[int]] = {}
    orient: dict[int, dict[str, str]] = {}
    for r in raw:
        try:
            oid, q = int(r["object_id"]), int(r.get("quantity", 1))
        except (KeyError, TypeError, ValueError) as exc:
            raise InvalidOperationError("each object needs an object_id and a whole-number quantity") from exc
        if q < 1 or q > 1000:
            raise InvalidOperationError("an object's quantity must be between 1 and 1000")
        out[oid] = q
        if r.get("loose_parts") is not None:
            try:
                loose[oid] = sorted({int(x) for x in r["loose_parts"]})
            except (TypeError, ValueError) as exc:
                raise InvalidOperationError("loose_parts must be a list of part numbers") from exc
        if r.get("loose_orient") is not None:
            orient[oid] = _clean_orient(r["loose_orient"], loose.get(oid) or [])
    return [{"object_id": k, "quantity": v, **({"loose_parts": loose[k]} if loose.get(k) else {}),
             **({"loose_orient": orient[k]} if orient.get(k) else {})} for k, v in sorted(out.items())]


def _clean_orient(raw: Any, loose_ids: list[int]) -> dict[str, str]:
    from app.services.assisted.plate import UPS
    if not isinstance(raw, dict):
        raise InvalidOperationError("loose_orient must map part numbers to a way up")
    out: dict[str, str] = {}
    for k, v in raw.items():
        if v not in UPS:
            raise InvalidOperationError(f"unknown print orientation {v!r}; choose one of {', '.join(UPS)}")
        if int(k) in loose_ids and v != "file":
            out[str(int(k))] = v
    return out


def save_model(s: Session, cfg: AppConfig, registry: FormatRegistry, product_id: int, asset_id: int, objects: list[dict[str, Any]],
               notes: str | None) -> ProductModel:
    if s.get(Product, product_id) is None:
        raise NotFoundError("product not found")
    a = s.get(Asset, asset_id)
    if a is None:
        raise NotFoundError("asset not found")
    if _ext(a) not in SUPPORTED:
        raise InvalidOperationError(f".{_ext(a) or '?'} files cannot be used as a product model (3MF, STL and OBJ only)")
    objs = _clean_objects(objects)
    if not objs:
        raise InvalidOperationError("choose at least one object that is part of the product")
    try:
        project, _sha = plate_service.project_for_asset(cfg, registry, a)
    except pj.ProjectError as exc:
        raise InvalidOperationError(str(exc)) from exc
    missing = [o["object_id"] for o in objs if o["object_id"] not in project.objects]
    if missing:
        raise InvalidOperationError(f"the file has no object(s) {missing}")
    m = _model(s, product_id)
    if m is None:
        m = ProductModel(product_id=product_id)
        s.add(m)
    old_loose = {o["object_id"]: o.get("loose_parts") for o in (m.objects_json or []) if o.get("loose_parts")}
    old_orient = {o["object_id"]: o.get("loose_orient") for o in (m.objects_json or []) if o.get("loose_orient")}
    for o in objs:
        # saving the object list without saying anything about loose parts (or their way up) keeps what the owner already set (only for the same file)
        if "loose_parts" not in o and o["object_id"] in old_loose and m.asset_sha256 == a.sha256:
            o["loose_parts"] = old_loose[o["object_id"]]
        if "loose_orient" not in o and o["object_id"] in old_orient and m.asset_sha256 == a.sha256 and o.get("loose_parts"):
            kept = {k: v for k, v in old_orient[o["object_id"]].items() if int(k) in o["loose_parts"]}
            if kept:
                o["loose_orient"] = kept
    m.asset_id, m.asset_sha256, m.objects_json = a.id, a.sha256, objs
    m.file_filaments_json = read_file_filaments(cfg, registry, a)
    if notes is not None:
        m.notes = notes
    s.flush()
    keep = {o["object_id"] for o in objs}
    for slot in s.scalars(select(ColourSlot).where(ColourSlot.product_model_id == m.id)):
        slot.object_ids_json = [i for i in (slot.object_ids_json or []) if i in keep]
    # Choosing the file for a product's model IS linking it (0.43.0): before this the owner had to link the file in Matching as well, or the
    # product still showed "no model". An existing confirmed link (any relationship type) is left alone.
    from app.services.matching.confirmation import link_manual
    if s.scalar(select(ProductAsset.id).where(ProductAsset.product_id == product_id, ProductAsset.asset_id == a.id,
                                              ProductAsset.status == "confirmed")) is None:
        link_manual(s, product_id, a.id, "primary_model", None, commit=False)
    return m


def set_loose_parts(s: Session, product_id: int, object_id: int, part_ids: list[int], orientation: dict[str, str] | None = None) -> ProductModel:
    """Parts of an object that print as their own pieces instead of in the assembled object (e.g. a head that is snapped on; D48).
    Everything not listed stays printed together, in the file's assembled position (print-in-place)."""
    m = _model(s, product_id)
    if m is None:
        raise NotFoundError("this product has no saved model")
    objs = [dict(o) for o in (m.objects_json or [])]
    target = next((o for o in objs if o["object_id"] == object_id), None)
    if target is None:
        raise InvalidOperationError(f"object {object_id} is not part of this product's model")
    ids = sorted({int(p) for p in part_ids})
    keep = orientation if orientation is not None else (target.get("loose_orient") or {})
    clean = _clean_orient(keep, ids)
    if ids:
        target["loose_parts"] = ids
    else:
        target.pop("loose_parts", None)
    if clean:
        target["loose_orient"] = clean
    else:
        target.pop("loose_orient", None)
    m.objects_json = objs          # new list object so the JSON column is seen as changed
    return m


# ---------------------------------------------------------------------------------------------------- the file's filaments are the colour slots (D66)

_DENSITY = {"PLA": 1.24, "PETG": 1.27, "ABS": 1.04, "ASA": 1.07, "TPU": 1.21, "PC": 1.20, "PA": 1.14, "NYLON": 1.14, "PVA": 1.19}


def _no_info() -> list[dict[str, Any]]:
    return [{"number": 1, "colour": None, "type": None, "density_g_cm3": None, "name": None}]


def read_file_filaments(cfg: AppConfig, registry: FormatRegistry, a: Asset) -> list[dict[str, Any]]:
    """The filaments the model file itself lists (a Bambu/Orca project's settings): [{number, colour, type, density_g_cm3, name}]. Files that
    list none (STL, OBJ, plain 3MF) have one slot, filament 1, with no colour. Read only."""
    if _ext(a) != "3mf":
        return _no_info()
    stream = None
    info: dict[str, Any] = {}
    try:
        stream, _size = open_asset(cfg, registry, a)
        with zipfile.ZipFile(stream) as zf:
            info = geometry.read_project_info(zf)
    except (OSError, zipfile.BadZipFile):
        info = {}
    finally:
        if stream is not None:
            stream.close()
    fils = info.get("filaments") or []
    if not fils:
        return _no_info()
    return [{"number": f["number"], "colour": f.get("colour"), "type": f.get("type"), "density_g_cm3": f.get("density_g_cm3"),
             "name": f.get("settings_id")} for f in fils]


def ensure_file_filaments(s: Session, cfg: AppConfig, registry: FormatRegistry, product_id: int) -> ProductModel | None:
    """Fill in the saved model's file filaments if it was saved before they were kept (read once, then stored)."""
    m = _model(s, product_id)
    if m is None or m.file_filaments_json is not None:
        return m
    a = s.get(Asset, m.asset_id) if m.asset_id else None
    if a is not None and a.availability_status == "available":
        m.file_filaments_json = read_file_filaments(cfg, registry, a)
    return m


def _hex(colour: Any) -> str | None:
    c = str(colour or "").strip()
    return c[:7].upper() if len(c) >= 7 and c.startswith("#") else None


def _placeholder_filament(s: Session, m: ProductModel, number: int, title: str) -> Filament:
    """The hidden filament that stands in for file filament `number` of this product: the file's own colour and material, default values for the
    rest. Made once per product and slot, never listed with the owner's filaments."""
    ff = next((x for x in (m.file_filaments_json or []) if x.get("number") == number), None)
    if ff is None:
        raise InvalidOperationError(f"the model file has no filament {number}")
    held = dict(m.slot_placeholders_json or {})
    f = s.get(Filament, held[str(number)]) if str(number) in held else None
    mat = (ff.get("type") or "PLA").strip() or "PLA"
    colour = _hex(ff.get("colour"))
    if f is None:
        f = Filament(name=f"Placeholder - {title} - filament {number}", material_type=mat, colour_hex=colour,
                     colour_name=f"filament {number} of the model file", diameter_mm=1.75,
                     density_g_cm3=ff.get("density_g_cm3") or _DENSITY.get(mat.upper(), 1.24), spool_weight_g=1000.0,
                     is_placeholder=True, is_hidden=True, is_active=True,
                     notes="Made by Assisted mode from the model file's own colour; default values. Not shown in the Filaments tab.")
        s.add(f)
        s.flush()
        held[str(number)] = f.id
        m.slot_placeholders_json = held
    elif colour and f.colour_hex != colour:
        f.colour_hex = colour
    return f


def set_variant_placeholders(s: Session, cfg: AppConfig, registry: FormatRegistry, product_id: int, variant_id: int, numbers: list[int]) -> None:
    """For each listed file filament: use the hidden placeholder filament (made now if it does not exist yet) for this variant."""
    m = ensure_file_filaments(s, cfg, registry, product_id)
    if m is None:
        raise InvalidOperationError("save the product's model (file + objects) first")
    v = s.get(Variant, variant_id)
    if v is None or v.product_id != product_id:
        raise NotFoundError("variant not found on this product")
    title = s.get(Product, product_id).title
    mapping = {n: _placeholder_filament(s, m, n, title).id for n in numbers}
    set_variant_paint(s, product_id, variant_id, mapping)


def delete_model(s: Session, product_id: int) -> None:
    m = _model(s, product_id)
    if m is None:
        raise NotFoundError("this product has no saved model")
    s.delete(m)


def _filament_brief(f: Filament | None) -> dict[str, Any] | None:
    if f is None:
        return None
    return {"id": f.id, "name": f.name, "colour_hex": f.colour_hex, "colour_name": f.colour_name, "material_type": f.material_type,
            "is_placeholder": bool(f.is_placeholder), "generated": bool(f.is_hidden), "density_g_cm3": f.density_g_cm3}


def model_dict(s: Session, product_id: int) -> dict[str, Any]:
    if s.get(Product, product_id) is None:
        raise NotFoundError("product not found")
    m = _model(s, product_id)
    variants = list(s.scalars(select(Variant).where(Variant.product_id == product_id).order_by(Variant.position, Variant.id)))
    if m is None:
        return {"product_id": product_id, "model": None, "slots": [], "variants": [{"id": v.id, "title": v.title, "sku": v.sku, "colours": []} for v in variants]}
    a = s.get(Asset, m.asset_id) if m.asset_id else None
    stale, stale_reason = False, None
    if a is None:
        stale, stale_reason = True, "the file is no longer in the library"
    elif a.availability_status != "available":
        stale, stale_reason = True, f"the file is {a.availability_status}"
    elif m.asset_sha256 and a.sha256 and m.asset_sha256 != a.sha256:
        stale, stale_reason = True, "the file has changed since the objects were chosen; check them again"
    slots = list(s.scalars(select(ColourSlot).where(ColourSlot.product_model_id == m.id).order_by(ColourSlot.sort_order, ColourSlot.id)))
    fil = {f.id: f for f in s.scalars(select(Filament).where(Filament.id.in_({sl.placeholder_filament_id for sl in slots if sl.placeholder_filament_id} |
                                                                          {x.filament_id for x in s.scalars(select(VariantColourMap).where(VariantColourMap.colour_slot_id.in_([sl.id for sl in slots] or [0]))) if x.filament_id})))}
    maps = {(x.variant_id, x.colour_slot_id): x for x in s.scalars(select(VariantColourMap).where(VariantColourMap.colour_slot_id.in_([sl.id for sl in slots] or [0])))}
    slot_rows = [{"id": sl.id, "name": sl.name, "sort_order": sl.sort_order, "object_ids": sl.object_ids_json or [],
                  "placeholder_filament": _filament_brief(fil.get(sl.placeholder_filament_id))} for sl in slots]
    var_rows = []
    for v in variants:
        cols = []
        for sl in slots:
            x = maps.get((v.id, sl.id))
            f = fil.get(x.filament_id) if x and x.filament_id else None
            cols.append({"slot_id": sl.id, "filament": _filament_brief(f), "unfilled": f is None})
        pm = paint_map(s, v.id)
        pf = {f.id: f for f in s.scalars(select(Filament).where(Filament.id.in_([x for x in pm.values() if x] or [0])))}
        numbers = sorted({x["number"] for x in (m.file_filaments_json or [])} | set(pm))
        var_rows.append({"id": v.id, "title": v.title, "sku": v.sku, "colours": cols,
                         "paint_colours": [{"paint_filament": n, "filament": _filament_brief(pf.get(pm.get(n))), "unfilled": pf.get(pm.get(n)) is None} for n in numbers]})
    return {"product_id": product_id,
            "model": {"id": m.id, "asset": _asset_row(a) if a else None, "objects": m.objects_json or [], "notes": m.notes, "stale": stale,
                      "stale_reason": stale_reason, "updated_at": m.updated_at},
            "slots": slot_rows, "file_filaments": m.file_filaments_json, "variants": var_rows}


# ---------------------------------------------------------------------------------------------------- colour slots

def _need_model(s: Session, product_id: int) -> ProductModel:
    m = _model(s, product_id)
    if m is None:
        raise InvalidOperationError("save the product's model (file + objects) first")
    return m


def _check_filament(s: Session, fid: int | None) -> None:
    if fid is not None and s.get(Filament, fid) is None:
        raise NotFoundError("filament not found")


def _check_objects(m: ProductModel, ids: list[int] | None) -> list[int] | None:
    if ids is None:
        return None
    allowed = {o["object_id"] for o in (m.objects_json or [])}
    bad = [i for i in ids if i not in allowed]
    if bad:
        raise InvalidOperationError(f"object(s) {bad} are not part of this product's model")
    return sorted(set(ids))


def add_slot(s: Session, product_id: int, name: str, object_ids: list[int] | None, placeholder_filament_id: int | None) -> ColourSlot:
    m = _need_model(s, product_id)
    name = name.strip()
    if not name:
        raise InvalidOperationError("a colour slot needs a name")
    if s.scalar(select(ColourSlot).where(ColourSlot.product_model_id == m.id, ColourSlot.name == name)) is not None:
        raise InvalidOperationError(f"there is already a colour slot called {name!r}")
    _check_filament(s, placeholder_filament_id)
    order = len(list(s.scalars(select(ColourSlot.id).where(ColourSlot.product_model_id == m.id))))
    slot = ColourSlot(product_model_id=m.id, name=name, sort_order=order, object_ids_json=_check_objects(m, object_ids) or [],
                      placeholder_filament_id=placeholder_filament_id)
    s.add(slot)
    s.flush()
    return slot


def _slot(s: Session, slot_id: int) -> tuple[ColourSlot, ProductModel]:
    slot = s.get(ColourSlot, slot_id)
    if slot is None:
        raise NotFoundError("colour slot not found")
    return slot, s.get(ProductModel, slot.product_model_id)


def edit_slot(s: Session, slot_id: int, data: dict[str, Any]) -> ColourSlot:
    slot, m = _slot(s, slot_id)
    if "name" in data and data["name"] is not None:
        name = data["name"].strip()
        if not name:
            raise InvalidOperationError("a colour slot needs a name")
        other = s.scalar(select(ColourSlot).where(ColourSlot.product_model_id == m.id, ColourSlot.name == name, ColourSlot.id != slot.id))
        if other is not None:
            raise InvalidOperationError(f"there is already a colour slot called {name!r}")
        slot.name = name
    if "object_ids" in data:
        slot.object_ids_json = _check_objects(m, data["object_ids"]) or []
    if "placeholder_filament_id" in data:
        _check_filament(s, data["placeholder_filament_id"])
        slot.placeholder_filament_id = data["placeholder_filament_id"]
    return slot


def delete_slot(s: Session, slot_id: int) -> None:
    slot, _m = _slot(s, slot_id)
    s.delete(slot)


def set_variant_colours(s: Session, product_id: int, variant_id: int, mapping: dict[int, int | None]) -> None:
    """mapping: colour_slot_id -> filament_id (None = leave the slot unfilled, i.e. placeholder defaults)."""
    m = _need_model(s, product_id)
    v = s.get(Variant, variant_id)
    if v is None or v.product_id != product_id:
        raise NotFoundError("variant not found on this product")
    slots = {sl.id for sl in s.scalars(select(ColourSlot).where(ColourSlot.product_model_id == m.id))}
    for slot_id, fid in mapping.items():
        if slot_id not in slots:
            raise InvalidOperationError(f"colour slot {slot_id} does not belong to this product's model")
        _check_filament(s, fid)
    for slot_id, fid in mapping.items():
        row = s.scalar(select(VariantColourMap).where(VariantColourMap.variant_id == variant_id, VariantColourMap.colour_slot_id == slot_id))
        if row is None:
            s.add(VariantColourMap(variant_id=variant_id, colour_slot_id=slot_id, filament_id=fid))
        else:
            row.filament_id = fid


def set_variant_paint(s: Session, product_id: int, variant_id: int, mapping: dict[int, int | None]) -> None:
    """mapping: project filament number (1-based, the model file's own paint) -> filament_id (None = unfilled: fallback price/density)."""
    _need_model(s, product_id)
    v = s.get(Variant, variant_id)
    if v is None or v.product_id != product_id:
        raise NotFoundError("variant not found on this product")
    for n, fid in mapping.items():
        if n < 1 or n > 64:
            raise InvalidOperationError(f"project filament number {n} is out of range (1-64)")
        _check_filament(s, fid)
    for n, fid in mapping.items():
        row = s.scalar(select(VariantPaintMap).where(VariantPaintMap.variant_id == variant_id, VariantPaintMap.paint_filament == n))
        if row is None:
            s.add(VariantPaintMap(variant_id=variant_id, paint_filament=n, filament_id=fid))
        else:
            row.filament_id = fid


def paint_map(s: Session, variant_id: int | None) -> dict[int, int | None]:
    if variant_id is None:
        return {}
    return {x.paint_filament: x.filament_id for x in s.scalars(select(VariantPaintMap).where(VariantPaintMap.variant_id == variant_id))}


def copy_variant_colours(s: Session, product_id: int, source_variant_id: int, target_variant_id: int) -> None:
    """Start a variant from another variant's filament mapping (same 3D model, then change the colours that differ)."""
    m = _need_model(s, product_id)
    for vid in (source_variant_id, target_variant_id):
        v = s.get(Variant, vid)
        if v is None or v.product_id != product_id:
            raise NotFoundError("variant not found on this product")
    slot_ids = [sl.id for sl in s.scalars(select(ColourSlot).where(ColourSlot.product_model_id == m.id))]
    src = {x.colour_slot_id: x.filament_id for x in s.scalars(select(VariantColourMap).where(
        VariantColourMap.variant_id == source_variant_id, VariantColourMap.colour_slot_id.in_(slot_ids or [0])))}
    set_variant_colours(s, product_id, target_variant_id, src)
    set_variant_paint(s, product_id, target_variant_id, paint_map(s, source_variant_id))
