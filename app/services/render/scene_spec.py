"""What Blender is asked to build for a product (D62): the spec JSON and the mesh arrays, made from the saved Product Model.

One instance of the product: every object chosen for the model once (its quantity is noted, not repeated), laid out in a row along X so
they do not overlap; the owner places them in Blender. Parts keep the file's own coordinates. Confirmed joints become pivots and the parts
hang from each other along the joint tree; unconfirmed candidates are ignored. Colour slots become materials: the variant's filament if a
variant is given, else the slot's placeholder filament, else grey. Painted colours inside a file are NOT built yet (listed as a warning)."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import AppConfig
from app.core.exceptions import InvalidOperationError
from app.models.asset import Asset
from app.models.product import Product, Variant
from app.models.product_model import ColourSlot, ProductJoint, ProductModel, VariantColourMap, VariantPaintMap
from app.models.production import Filament
from app.services.asset_indexer.formats import FormatRegistry
from app.services.assisted import geometry, joint_service, plate
from app.services.filaments.material import generate_material, recipe_for_filament
from app.services.vision.images import open_asset

SPEC_VERSION = 1
OBJECT_GAP_MM = 15.0
MAX_TRIANGLES = 1_500_000        # more than this and the scene is refused: a scene this big is not one product's model


def scene_dir(cfg: AppConfig, product_id: int):
    return cfg.data_dir / "render" / f"product_{int(product_id)}"


def _model(s: Session, product_id: int) -> ProductModel:
    m = s.scalar(select(ProductModel).where(ProductModel.product_id == product_id))
    if m is None:
        raise InvalidOperationError("this product has no saved model yet; choose its file and objects in Assisted mode first")
    return m


def _slot_material(slot: ColourSlot, filament: Filament | None, how: str) -> dict[str, Any]:
    if filament is not None:
        recipe = dict(filament.material_json or recipe_for_filament(filament))
        recipe["forge_source"] = f"{how}: {filament.name}"
        return {"name": slot.name, "filament": {"id": filament.id, "name": filament.name, "colour_hex": filament.colour_hex}, "source": how, "material": recipe}
    recipe = generate_material(name=slot.name)
    recipe["forge_source"] = "unfilled: grey"
    return {"name": slot.name, "filament": None, "source": "unfilled", "material": recipe}


def inputs_signature(s: Session, product_id: int, variant_id: int | None) -> str:
    """A hash of everything the scene is built from that lives in the database (not the mesh file itself): used to say 'the scene is older than your model'."""
    m = _model(s, product_id)
    parts: dict[str, Any] = {"asset": m.asset_sha256, "objects": m.objects_json, "variant": variant_id, "v": SPEC_VERSION}
    parts["joints"] = [[j.id, j.object_id, j.owner_kind or j.kind, j.part_a, j.part_b, j.centre_json, j.axis_json, j.limit_min_deg, j.limit_max_deg]
                       for j in s.scalars(select(ProductJoint).where(ProductJoint.product_model_id == m.id, ProductJoint.status == "confirmed")
                                          .order_by(ProductJoint.id))]
    slots = list(s.scalars(select(ColourSlot).where(ColourSlot.product_model_id == m.id).order_by(ColourSlot.sort_order, ColourSlot.id)))
    maps = {r.colour_slot_id: r.filament_id for r in s.scalars(select(VariantColourMap).where(VariantColourMap.variant_id == variant_id))} if variant_id else {}
    fids = {fid for fid in [*(sl.placeholder_filament_id for sl in slots), *maps.values()] if fid}
    fil = {f.id: [f.colour_hex, f.finish, f.roughness, f.reflectivity, f.transmission_distance_mm, f.name]
           for f in s.scalars(select(Filament).where(Filament.id.in_(fids)))} if fids else {}
    parts["slots"] = [[sl.id, sl.name, sl.object_ids_json, sl.placeholder_filament_id, maps.get(sl.id), fil.get(maps.get(sl.id) or sl.placeholder_filament_id)] for sl in slots]
    pmap = {x.paint_filament: x.filament_id for x in s.scalars(select(VariantPaintMap).where(VariantPaintMap.variant_id == variant_id))} if variant_id else {}
    pfil = {f.id: [f.colour_hex, f.finish, f.roughness, f.reflectivity, f.transmission_distance_mm, f.name] for f in s.scalars(select(Filament).where(Filament.id.in_({v for v in pmap.values() if v})))} if any(pmap.values()) else {}
    parts["paint"] = sorted([n, fid, pfil.get(fid)] for n, fid in pmap.items())
    from app.services.assisted import connect_service
    parts["connections"] = [[c["id"], c["body"], c["moved"], c["M"], c["joint"]] for c in connect_service.scene_links(s, product_id)]
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()


def _indexed(tris: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Triangle soup (n,3,3) -> shared vertices and faces, so Blender gets a proper mesh."""
    flat = np.round(tris.reshape(-1, 3).astype(np.float64), 5)
    uniq, inv = np.unique(flat, axis=0, return_inverse=True)
    faces = inv.reshape(-1, 3).astype(np.int32)
    keep = (faces[:, 0] != faces[:, 1]) & (faces[:, 1] != faces[:, 2]) & (faces[:, 0] != faces[:, 2])
    return uniq.astype(np.float32), faces[keep], keep


def paint_definitions(s: Session, variant_id: int | None, numbers: list[int], project: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """One material per project filament number the file paints with (D65). Each takes the variant's mapped filament; with no mapping, the colour
    the file itself gives that filament (what the model looks like in the slicer); with neither, grey. Same recipe rules as the colour slots."""
    maps = {x.paint_filament: x.filament_id for x in s.scalars(select(VariantPaintMap).where(VariantPaintMap.variant_id == variant_id))} if variant_id else {}
    fil = {f.id: f for f in s.scalars(select(Filament).where(Filament.id.in_({v for v in maps.values() if v})))} if any(maps.values()) else {}
    out: dict[int, dict[str, Any]] = {}
    for n in numbers:
        name = f"Project filament {n}"
        f = fil.get(maps.get(n) or 0)
        if f is not None:
            recipe = dict(f.material_json or recipe_for_filament(f))
            recipe["forge_source"] = f"variant filament: {f.name}"
            out[n] = {"number": n, "name": name, "source": "variant filament", "filament": {"id": f.id, "name": f.name, "colour_hex": f.colour_hex}, "material": recipe}
            continue
        col = (project[n - 1].get("colour") if 0 < n <= len(project) else None)
        if isinstance(col, str) and re.fullmatch(r"#[0-9A-Fa-f]{6}([0-9A-Fa-f]{2})?", col):
            recipe = generate_material(name=name, colour_hex=col[:7])
            recipe["forge_source"] = f"the file's own colour {col[:7]}"
            out[n] = {"number": n, "name": name, "source": "file colour", "filament": None, "material": recipe}
        else:
            recipe = generate_material(name=name)
            recipe["forge_source"] = "unfilled: grey"
            out[n] = {"number": n, "name": name, "source": "unfilled", "filament": None, "material": recipe}
    return out


def slot_definitions(s: Session, m: ProductModel, variant_id: int | None) -> tuple[list[dict[str, Any]], dict[int, str]]:
    """One material definition per colour slot (the variant's filament, else the slot's placeholder filament, else grey) and which slot each object is in."""
    slots = list(s.scalars(select(ColourSlot).where(ColourSlot.product_model_id == m.id).order_by(ColourSlot.sort_order, ColourSlot.id)))
    maps = {r.colour_slot_id: r.filament_id for r in s.scalars(select(VariantColourMap).where(VariantColourMap.variant_id == variant_id))} if variant_id else {}
    fids = {fid for fid in [*(sl.placeholder_filament_id for sl in slots), *maps.values()] if fid}
    fil = {f.id: f for f in s.scalars(select(Filament).where(Filament.id.in_(fids)))} if fids else {}
    slot_defs: list[dict[str, Any]] = []
    slot_of_object: dict[int, str] = {}
    for sl in slots:
        if maps.get(sl.id) and fil.get(maps[sl.id]):
            slot_defs.append(_slot_material(sl, fil[maps[sl.id]], "variant filament"))
        elif sl.placeholder_filament_id and fil.get(sl.placeholder_filament_id):
            slot_defs.append(_slot_material(sl, fil[sl.placeholder_filament_id], "placeholder filament"))
        else:
            slot_defs.append(_slot_material(sl, None, "unfilled"))
        for oid in sl.object_ids_json or []:
            slot_of_object.setdefault(int(oid), sl.name)
    return slot_defs, slot_of_object


def _layer_axes(oid: int, row: dict[str, Any], tris: np.ndarray, recs: list[dict[str, Any]], part_defs: list[dict[str, Any]], matrix: Any,
                warnings: list[str]) -> None:
    """For each part: the direction the printer's layers stack in, in the part's own coordinates, and where layer 0 sits (D64).

    `layer_axis` is a vector n such that `n . p - layer_zero` is the height above the bed, in millimetres, of the point p of the part as it was printed
    (the file's own placement decides the way up, a loose part's chosen way up is applied on top, exactly as the slicing plate does it). Parts printed
    together in one piece share one layer_zero (the piece's lowest point); a loose part is its own piece."""
    lin = np.eye(3) if matrix is None else np.asarray(matrix, dtype=np.float64).reshape(4, 4)[:3, :3]
    wanted = [int(x) for x in (row.get("loose_parts") or [])]
    orient = row.get("loose_orient") or {}
    by_id = {r["part_id"]: r for r in recs}
    take = [p for p in wanted if p in by_id]
    if not take or len(take) == len(by_id):
        take = []                                              # nothing loose, or everything loose (printed as one assembled piece, like slicing does)
    pieces: list[tuple[list[int], np.ndarray]] = []
    rest = [r["part_id"] for r in recs if r["part_id"] not in take]
    if rest:
        pieces.append((rest, lin))
    for p in take:
        up = orient.get(str(p), "file")
        sub = tris[by_id[p]["start"]:by_id[p]["start"] + by_id[p]["count"]]
        if up == "auto":
            up, _over, _contact = plate.choose_up(sub, matrix)
        if up not in plate.UPS:
            warnings.append(f"object {oid}: part {p} has an unknown print orientation {up!r}; the file's was used for its layer lines")
            up = "file"
        pieces.append(([p], plate.rotation_for_up(up)[:3, :3] @ lin))
    defs = {d["part_id"]: d for d in part_defs}
    for ids, rot in pieces:
        n = rot.T @ np.array([0.0, 0.0, 1.0])                # the print's height of a point p is (rot @ p).z = n . p
        pts = np.concatenate([tris[by_id[i]["start"]:by_id[i]["start"] + by_id[i]["count"]].reshape(-1, 3) for i in ids])
        zero = float((pts @ n).min())
        for i in ids:
            if i in defs:
                defs[i]["layer_axis"] = [round(float(x), 6) for x in n]
                defs[i]["layer_zero"] = round(zero, 5)


def _connections(s: Session, product_id: int, out_objects: list[dict[str, Any]], warnings: list[str]) -> list[dict[str, Any]]:
    """Place the pieces of every saved ball-and-socket connection as assembled (D74): the appendage objects get a full placement relative to the body,
    and a pivot empty is made at the ball centre. Only for the scene; the plate that is sliced keeps each object's own place and orientation."""
    from app.services.assisted import connect_service
    by_id = {o["object_id"]: o for o in out_objects}
    out: list[dict[str, Any]] = []
    for L in connect_service.scene_links(s, product_id):
        try:
            body = int(L["body"])
            moved = [int(i) for i in L["moved"]]
        except ValueError:
            continue
        missing = [i for i in [body, *moved] if i not in by_id]
        if missing:
            warnings.append(f"connection '{L['name']}' names object(s) {missing} that are not in the product model; it was left out of the scene")
            continue
        P_body, M = np.array(L["poses"][str(body)], float), np.array(L["M"], float)
        inv = np.linalg.inv(P_body)
        T_off = np.eye(4)
        T_off[:3, 3] = by_id[body]["offset"]
        for oid in moved:
            by_id[oid]["matrix"] = (T_off @ inv @ M @ np.array(L["poses"][str(oid)], float)).reshape(-1).round(7).tolist()
            by_id[oid]["connected_to"] = body
        j = L.get("joint") or {}
        pivot = axis = None
        if j.get("pivot") is not None:
            sc = np.cbrt(abs(np.linalg.det(P_body[:3, :3]))) or 1.0
            R_b, t_b = P_body[:3, :3] / sc, P_body[:3, 3]                    # the body frame the pivot is given in: its own axes, real mm
            plate_pivot = R_b @ np.asarray(j["pivot"], float) + t_b
            pivot = (T_off @ inv @ np.append(plate_pivot, 1.0))[:3].round(5).tolist()
            if j.get("axis") is not None:
                ax = inv[:3, :3] @ (R_b @ np.asarray(j["axis"], float))
                axis = (ax / (np.linalg.norm(ax) or 1.0)).round(6).tolist()
        out.append({"id": L["id"], "name": L["name"], "body_object": body, "moved_objects": moved, "pivot": pivot, "axis": axis})
    return out


def build_spec(s: Session, cfg: AppConfig, registry: FormatRegistry, product_id: int, variant_id: int | None = None
               ) -> tuple[dict[str, Any], dict[str, np.ndarray]]:
    m = _model(s, product_id)
    product = s.get(Product, product_id)
    if variant_id is not None:
        v = s.get(Variant, variant_id)
        if v is None or v.product_id != product_id:
            raise InvalidOperationError("that variant does not belong to this product")
    a = s.get(Asset, m.asset_id) if m.asset_id else None
    if a is None:
        raise InvalidOperationError("the model's file is no longer in the library; choose the file again in Assisted mode")
    if a.availability_status != "available":
        raise InvalidOperationError(f"{a.filename} is {a.availability_status}; scan again or choose another file")
    if m.asset_sha256 and a.sha256 and m.asset_sha256 != a.sha256:
        raise InvalidOperationError("the file has changed since the objects were chosen; open the product model and check them again")
    wanted = m.objects_json or []
    if not wanted:
        raise InvalidOperationError("the product model has no objects")

    stream = None
    parts_info: dict[int, list[dict[str, Any]]] = {}
    paint_codes: dict[int, list[str | None]] = {}
    scene_codes: dict[int, list[str | None]] = {}
    info: dict[str, Any] = {}
    try:
        stream, size = open_asset(cfg, registry, a)
        _kind, objs, placements, load_warnings = geometry.load_objects(stream, (a.extension or "").lstrip("."), size, parts_out=parts_info,
                                                                       paint_out=paint_codes, info_out=info, scene_paint_out=scene_codes)
    except geometry.SceneError as exc:
        raise InvalidOperationError(str(exc)) from exc
    except OSError as exc:
        raise InvalidOperationError(f"cannot read {a.filename}: {exc}") from exc
    finally:
        if stream is not None:
            stream.close()

    _model_row, confirmed = joint_service._confirmed_by_object(s, product_id)
    slot_defs, slot_of_object = slot_definitions(s, m, variant_id)

    project = (info.get("project") or {}).get("filaments") or []
    used_paint: set[int] = set()
    split_triangles = 0
    first: dict[int, Any] = {}
    for oid_, _iid, _plate, mat in placements:
        first.setdefault(oid_, mat)
    warnings: list[str] = list(load_warnings)
    arrays: dict[str, np.ndarray] = {}
    out_objects: list[dict[str, Any]] = []
    next_x = 0.0
    total_tris = 0
    for row in wanted:
        oid = int(row["object_id"])
        if oid not in objs:
            warnings.append(f"object {oid} is not readable in the file any more and was left out")
            continue
        name, tris, _n = objs[oid]
        recs = [r for r in parts_info.get(oid, []) if not r["ignored"] and r["count"] > 0]
        if not recs:
            warnings.append(f"object {oid} ({name}) has no printable triangles and was left out")
            continue
        loose = set(row.get("loose_parts") or [])
        part_defs = []
        painted_total = sum(sum(r["painted"].values()) for r in parts_info.get(oid, []))
        codes = scene_codes.get(oid)
        # The scene shows the paint the file has, mirrored pieces included (D87): a mirror only changes which corner a split code's sub-triangles start at,
        # and the colour that covers most of a triangle does not depend on that. Slicing is stricter (D43) and unchanged. Codes that could not be read
        # leave their triangles on the default filament, with a note, instead of throwing the whole object's paint away.
        carried = bool(painted_total) and codes is not None
        if painted_total and not carried:
            warnings.append(f"object {oid} has painted triangles whose codes could not be read; it uses its colour slot instead")
        elif carried:
            read = sum(1 for c in codes if c)
            if read < painted_total:
                warnings.append(f"object {oid}: {painted_total - read} of {painted_total} painted triangles had no readable paint code; they take the object's default filament")
            if plate.is_mirror(first.get(oid)) or any(r.get("paint_mirrored") for r in parts_info.get(oid, [])):
                warnings.append(f"object {oid} is mirrored in the file; its painted colours are drawn, but the layout of split regions in a mirrored piece is approximate")
        default_n = 1
        if carried:
            default_n = int((info.get("object_extruder") or {}).get(oid, 1) or 1)
            if project and default_n > len(project):
                default_n = 1
        for r in recs:
            sub = tris[r["start"]:r["start"] + r["count"]]
            tri_codes = codes[r["start"]:r["start"] + r["count"]] if carried else None
            nums = None
            if carried and tri_codes is not None:
                # subdivide split-painted triangles so colour boundaries follow the real paint regions (not whole-triangle guesses)
                simple_all = True
                for c in tri_codes:
                    if c and geometry.paint_extruder(c) is None:
                        simple_all = False
                        break
                if simple_all:
                    nums = np.empty(len(tri_codes), dtype=np.int16)
                    for i, c in enumerate(tri_codes):
                        simple = geometry.paint_extruder(c) if c else None
                        n = simple if simple is not None else default_n
                        nums[i] = n if (not project or n <= len(project)) else default_n
                else:
                    new_tris = []
                    new_nums = []
                    for i, c in enumerate(tri_codes):
                        tri = sub[i]
                        if c and geometry.paint_extruder(c) is None:
                            pieces = geometry.paint_subtriangles(c, tri)
                            split_triangles += 1
                            for tsub, state in pieces:
                                n = int(state) if int(state) > 0 else default_n
                                if project and n > len(project):
                                    n = default_n
                                new_tris.append(tsub.astype(np.float64))
                                new_nums.append(n)
                        else:
                            simple = geometry.paint_extruder(c) if c else None
                            n = simple if simple is not None else default_n
                            if project and n > len(project):
                                n = default_n
                            new_tris.append(tri.astype(np.float64))
                            new_nums.append(int(n))
                    if new_tris:
                        sub = np.array(new_tris, dtype=np.float64)
                        nums = np.array(new_nums, dtype=np.int16)
            v, f, keep = _indexed(sub)
            if len(f) == 0:
                warnings.append(f"part {r['part_id']} of object {oid} has no usable triangles and was left out")
                continue
            key = f"o{oid}_p{r['part_id']}"
            arrays[key + "_v"], arrays[key + "_f"] = v, f
            total_tris += len(f)
            pd = {"part_id": r["part_id"], "name": r["name"] or f"part {r['part_id']}", "mesh_key": key, "slot": slot_of_object.get(oid), "loose": r["part_id"] in loose}
            if carried:
                if nums is None:
                    nums = np.full(len(f), default_n, dtype=np.int16)
                else:
                    nums = np.asarray(nums, dtype=np.int16)[keep]
                arrays[key + "_n"] = nums
                pd["paint_filaments"] = sorted(int(x) for x in set(nums.tolist()))
                pd["slot"] = None                                 # painted objects leave their colour slot, as in slicing (D44)
                used_paint.update(pd["paint_filaments"])
            part_defs.append(pd)
        if total_tris > MAX_TRIANGLES:
            raise InvalidOperationError(f"the product's objects have more than {MAX_TRIANGLES:,} triangles; too large to build as one scene")
        _layer_axes(oid, row, tris, recs, part_defs, first.get(oid), warnings)
        used = {p["part_id"] for p in part_defs}
        joints: list[dict[str, Any]] = []
        rows = confirmed.get(oid)
        if rows:
            st, _names = joint_service._structure(rows, None)
            for g in st["groups"]:
                for t in g["tree"]:
                    if t["parent"] in used and t["child"] in used:
                        joints.append({"joint_id": t["joint_id"], "parent": t["parent"], "child": t["child"], "kind": t["kind"], "state": t["state"],
                                       "axis": t.get("axis"), "centre": t["centre"], "limit": t.get("limit")})
            warnings.extend(f"object {oid}: {w}" for w in st["warnings"])
        # lay the objects out in a row: this object starts one gap after the previous one's right edge
        mins, maxs = tris.reshape(-1, 3).min(axis=0), tris.reshape(-1, 3).max(axis=0)
        offset = [float(next_x - mins[0]), 0.0, 0.0]
        next_x = float(maxs[0] + offset[0] + OBJECT_GAP_MM)
        out_objects.append({"object_id": oid, "name": name or f"object {oid}", "quantity": int(row.get("quantity", 1)), "offset": offset,
                            "parts": part_defs, "joints": joints, "size_mm": [round(float(x), 2) for x in (maxs - mins)]})
    if not out_objects:
        raise InvalidOperationError("nothing in the product model could be built into a scene")
    if len(out_objects) > 1 or any(o["quantity"] > 1 for o in out_objects):
        warnings.append("one of each object is built, laid out in a row; a product that needs several of an object shows it once")
    connections = _connections(s, product_id, out_objects, warnings)
    if split_triangles:
        warnings.append(f"{split_triangles} painted triangle(s) had split colour regions; they were subdivided to follow the paint boundaries")
    paint_defs = paint_definitions(s, variant_id, sorted(used_paint), project)
    if used_paint:
        warnings.append("painted objects take their colours from the file's paint: each project filament number is a material, recoloured per variant "
                        "from the variant's paint-colour mapping (else the file's own colour)")
    grey = generate_material(name="no colour slot")
    grey["forge_source"] = "object not in any colour slot: grey"
    spec = {"version": SPEC_VERSION, "product": {"id": product_id, "name": (product.title if product else None) or f"product {product_id}"},
            "variant_id": variant_id, "source": {"asset_id": a.id, "filename": a.filename, "sha256": a.sha256}, "objects": out_objects,
            "slots": slot_defs, "connections": connections, "paint": list(paint_defs.values()), "project_filaments": project, "default_material": grey, "warnings": warnings}
    return spec, arrays
