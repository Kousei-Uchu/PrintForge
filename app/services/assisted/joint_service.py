"""Joint candidates for a product model: run the detector over the model's objects, keep the owner's decisions across re-runs, list and decide.

Detection only looks *inside* one object (between its parts), because that is what a slicer project 3MF gives: an object made of several
parts that sit in their assembled positions. Separate objects on a plate are laid out apart and are not compared (DECISIONS D39).
Nothing here changes the owner's file.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

import numpy as np
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.config import AppConfig
from app.core.exceptions import InvalidOperationError, NotFoundError
from app.models.asset import Asset
from app.models.product_model import ProductJoint, ProductModel, ProductPose
from app.services.asset_indexer.formats import FormatRegistry
from app.services.assisted import between, geometry, joints, kinematics, mating
from app.services.vision.images import open_asset

STATUSES = ("candidate", "confirmed", "rejected")
KINDS = ("revolute", "spherical", "contact")
DEFAULT_LO, DEFAULT_HI = -kinematics.DEFAULT_RANGE_DEG, kinematics.DEFAULT_RANGE_DEG
MATCH_DISTANCE_MM = 1.0          # a re-detected joint this close to a saved one (same parts) is the same joint


MAX_JOINT_PARTS = 60          # joint detection compares neighbouring pieces one pair at a time; a 324-link mail is not worth it (D55)

def _model(s: Session, product_id: int) -> ProductModel:
    m = s.execute(select(ProductModel).where(ProductModel.product_id == product_id)).scalar_one_or_none()
    if m is None:
        raise NotFoundError("this product has no saved model yet; choose a file and its objects first")
    return m


def joint_dict(j: ProductJoint, *, overlay: bool = False) -> dict[str, Any]:
    d = {"id": j.id, "object_id": j.object_id, "object_b_id": j.object_b_id, "is_between": j.object_b_id is not None,
         "assembly": ((j.assembly_json or {}).get("mode") if j.object_b_id is not None else None), "key": j.key, "kind": j.kind, "owner_kind": j.owner_kind, "effective_kind": j.owner_kind or j.kind,
         "status": j.status, "part_a": j.part_a, "part_b": j.part_b, "part_a_name": j.part_a_name, "part_b_name": j.part_b_name,
         "centre": j.centre_json, "axis": j.axis_json, "radius_a_mm": j.radius_a_mm, "radius_b_mm": j.radius_b_mm, "clearance_mm": j.clearance_mm,
         "confidence": j.confidence, "alternatives": j.alternatives_json or [], "evidence": j.evidence_json or {}, "seen_in_last_run": j.seen_in_last_run,
         "source_sha256": j.source_sha256, "notes": j.notes, "limit_min_deg": j.limit_min_deg, "limit_max_deg": j.limit_max_deg,
         "detected_at": j.detected_at.isoformat() if j.detected_at else None, "decided_at": j.decided_at.isoformat() if j.decided_at else None}
    if overlay:
        d["overlay"] = j.overlay_json or []
    return d


def list_joints(s: Session, product_id: int, *, overlay: bool = True) -> dict[str, Any]:
    m = _model(s, product_id)
    keep = {o["object_id"] for o in (m.objects_json or [])}
    rows = [j for j in s.execute(select(ProductJoint).where(ProductJoint.product_model_id == m.id)
                                 .order_by(ProductJoint.object_id, ProductJoint.confidence.desc(), ProductJoint.id)).scalars()
            if j.object_id in keep and (j.object_b_id is None or j.object_b_id in keep)]
    a = s.get(Asset, m.asset_id) if m.asset_id else None
    stale = bool(a and m.asset_sha256 and a.sha256 and m.asset_sha256 != a.sha256)
    cur = a.sha256 if a else None
    out = []
    for j in rows:
        d = joint_dict(j, overlay=overlay)
        d["stale"] = bool(j.source_sha256 and cur and j.source_sha256 != cur)      # measured on a different version of the file
        out.append(d)
    return {"product_id": product_id, "model_id": m.id, "joints": out,
            "counts": {st: sum(1 for j in rows if j.status == st) for st in STATUSES}, "stale_model": stale}


def _centre_close(saved: list[float] | None, new: list[float]) -> float:
    if not saved:
        return float("inf")
    return float(np.linalg.norm(np.asarray(saved, float) - np.asarray(new, float)))


def detect(s: Session, cfg: AppConfig, registry: FormatRegistry, product_id: int, *, object_ids: list[int] | None = None,
           params: joints.JointParams | None = None) -> dict[str, Any]:
    """Run the detector on the model's objects (or the given subset) and merge the result with what is saved. Decisions are never overridden."""
    m = _model(s, product_id)
    a = s.get(Asset, m.asset_id) if m.asset_id else None
    if a is None:
        raise InvalidOperationError("the model's file is no longer in the library; choose the file again")
    if a.availability_status != "available":
        raise InvalidOperationError(f"{a.filename} is {a.availability_status}; scan again or choose another file")
    if m.asset_sha256 and a.sha256 and m.asset_sha256 != a.sha256:
        raise InvalidOperationError("the file has changed since the objects were chosen; open the product model and check them again")
    wanted = [o["object_id"] for o in (m.objects_json or [])]
    if object_ids is not None:
        bad = [o for o in object_ids if o not in wanted]
        if bad:
            raise InvalidOperationError(f"object(s) {bad} are not part of this product's model")
        wanted = list(object_ids)
    stream = None
    parts_info: dict[int, list[dict[str, Any]]] = {}
    try:
        stream, size = open_asset(cfg, registry, a)
        _kind, objs, placements, load_warnings = geometry.load_objects(stream, (a.extension or "").lstrip("."), size, parts_out=parts_info)
    except geometry.SceneError as exc:
        raise InvalidOperationError(str(exc)) from exc
    except OSError as exc:
        raise InvalidOperationError(f"cannot read {a.filename}: {exc}") from exc
    finally:
        if stream is not None:
            stream.close()

    warnings: list[str] = []
    skipped: list[dict[str, Any]] = []
    found_total = 0
    now = datetime.now(timezone.utc)
    for oid in wanted:
        if oid not in objs:
            skipped.append({"object_id": oid, "reason": "not readable in the file any more"})
            continue
        name, tris, _n = objs[oid]
        recs = [r for r in parts_info.get(oid, []) if not r["ignored"] and r["count"] > 0]
        if len(recs) < 2:
            skipped.append({"object_id": oid, "name": name, "reason": "one solid part only; joints are looked for between the parts of an object"})
            s.execute(delete(ProductJoint).where(ProductJoint.product_model_id == m.id, ProductJoint.object_id == oid,
                                                 ProductJoint.object_b_id.is_(None), ProductJoint.status == "candidate"))
            continue
        if len(recs) > MAX_JOINT_PARTS:
            skipped.append({"object_id": oid, "name": name, "reason": f"{len(recs)} pieces: too many to find joints one by one (more than {MAX_JOINT_PARTS}); "
                                                                      "for chainmail-like objects use Show structure, the links are all joined alike"})
            continue
        parts = {r["part_id"]: tris[r["start"]:r["start"] + r["count"]] for r in recs}
        names = {r["part_id"]: (r["name"] or f"part {r['part_id']}") for r in recs}
        scale = geometry.uniform_scale(geometry.first_matrices(placements).get(oid))
        if scale is None:
            warnings.append(f"object {oid}: it is stretched unevenly on the plate, so joint distances are measured in the file's own units and may be off")
            scale = 1.0
        res = joints.detect_joints(parts, names, object_id=oid, params=params, scale=scale)
        warnings.extend(f"object {oid}: {w}" for w in res["warnings"])
        saved = list(s.execute(select(ProductJoint).where(ProductJoint.product_model_id == m.id, ProductJoint.object_id == oid,
                                                                                ProductJoint.object_b_id.is_(None))).scalars())
        for j in saved:
            j.seen_in_last_run = False
        matched: set[int] = set()
        for f in res["joints"]:
            pair = {f["part_a"], f["part_b"]}
            best, best_d = None, MATCH_DISTANCE_MM
            for j in saved:
                if j.id in matched or {j.part_a, j.part_b} != pair:
                    continue
                d = _centre_close(j.centre_json, f["centre"])
                if d <= best_d:
                    best, best_d = j, d
            row = best or ProductJoint(product_model_id=m.id, object_id=oid, key=f["key"], status="candidate")
            if best is None:
                # a rounding flip can give a key that already exists on another row of this object: make it unique instead of failing
                taken = {j.key for j in saved}
                while row.key in taken:
                    row.key = row.key[:-1] + ("0" if row.key[-1] != "0" else "1")
                s.add(row)
                saved.append(row)
            else:
                matched.add(best.id)
            row.kind, row.part_a, row.part_b = f["kind"], f["part_a"], f["part_b"]
            row.part_a_name, row.part_b_name = f["part_a_name"], f["part_b_name"]
            row.centre_json, row.axis_json = f["centre"], f["axis"]
            row.radius_a_mm, row.radius_b_mm, row.clearance_mm = f["radius_a_mm"], f["radius_b_mm"], f["clearance_mm"]
            row.confidence = f["confidence"]
            row.alternatives_json, row.evidence_json, row.overlay_json = f["alternatives"], f["evidence"], f["overlay"]
            row.seen_in_last_run, row.source_sha256, row.detected_at = True, a.sha256, now
            found_total += 1
        for j in saved:
            if j.id is not None and not j.seen_in_last_run and j.status == "candidate":
                s.delete(j)
        s.flush()
    shapes, scales, seen = {}, {}, set()                     # one of each different shape, for joints between separate objects (D70)
    first = geometry.first_matrices(placements)
    for oid in wanted:
        if oid in objs and len(objs[oid][1]) not in seen:
            seen.add(len(objs[oid][1]))
            shapes[oid] = objs[oid][1]
            scales[oid] = geometry.uniform_scale(first.get(oid)) or 1.0
    ran_between = 2 <= len(shapes) <= 6
    between_found = mating.ball_sockets(shapes, scales) if ran_between else []
    for b in between_found:
        b["ball_name"], b["socket_name"] = objs[b["ball_object"]][0], objs[b["socket_object"]][0]
    if ran_between:
        found_total += _store_between(s, m, a, between_found, first, objs, now)
    out = list_joints(s, product_id)
    out.update({"between_objects": between_found, "skipped": skipped, "warnings": warnings + [w for w in load_warnings if "not printed as solid" in w][:2], "found": found_total,
                "note": "These are heuristic candidates, not facts. Confirm, reject or re-type each one; decisions survive a re-run."})
    return out


def _store_between(s: Session, m: ProductModel, a: Asset, found: list[dict[str, Any]], first: dict[int, Any], objs: dict[int, Any], now: datetime) -> int:
    """Save the ball-and-socket pairs found between separate objects (D71). One row per (ball object, socket object); a re-run refreshes the measurements
    and the plate-space data but never the owner's decision, correction or assembly choice. Undecided rows that are not found again are dropped."""
    saved = list(s.execute(select(ProductJoint).where(ProductJoint.product_model_id == m.id, ProductJoint.object_b_id.is_not(None))).scalars())
    for j in saved:
        j.seen_in_last_run = False
    stored = 0
    for f in found:
        oa, ob = f["ball_object"], f["socket_object"]
        row = next((j for j in saved if j.object_id == oa and j.object_b_id == ob), None)
        if row is None:
            row = ProductJoint(product_model_id=m.id, object_id=oa, object_b_id=ob, key=f"x{oa}-{ob}"[:24], status="candidate", part_a=0, part_b=0)
            s.add(row)
            saved.append(row)
        world = between.world_data(first.get(oa), first.get(ob), f["ball_centre"], f["socket_centre"], f.get("ball_dir"), f.get("socket_dir"))
        row.kind = "spherical"
        row.part_a_name, row.part_b_name = f["ball_name"], f["socket_name"]
        row.centre_json, row.axis_json = f["ball_centre"], None
        row.radius_a_mm, row.radius_b_mm = f["ball_radius_mm"], f["socket_radius_mm"]
        row.clearance_mm = round(f["socket_radius_mm"] - f["ball_radius_mm"], 3)
        row.confidence = f["confidence"]
        row.alternatives_json, row.overlay_json = [], []
        row.evidence_json = {"between_objects": True, "socket_centre": f["socket_centre"], "world": world}
        if not (row.assembly_json or {}).get("mode"):
            row.assembly_json = {"mode": between.default_mode(world)}
        row.seen_in_last_run, row.source_sha256, row.detected_at = True, a.sha256, now
        stored += 1
    for j in saved:
        if j.id is not None and not j.seen_in_last_run and j.status == "candidate":
            s.delete(j)
    s.flush()
    return stored


def _limit_of(j: ProductJoint) -> list[float] | None:
    if j.limit_min_deg is None and j.limit_max_deg is None:
        return None
    return [DEFAULT_LO if j.limit_min_deg is None else j.limit_min_deg, DEFAULT_HI if j.limit_max_deg is None else j.limit_max_deg]


def decide(s: Session, joint_id: int, *, status: str | None = None, owner_kind: str | None = None, clear_owner_kind: bool = False,
           notes: str | None = None, limit_min_deg: float | None = None, limit_max_deg: float | None = None, clear_limits: bool = False,
           assembly: str | None = None) -> ProductJoint:
    j = s.get(ProductJoint, joint_id)
    if j is None:
        raise NotFoundError("joint not found")
    if assembly is not None:
        if j.object_b_id is None:
            raise InvalidOperationError("assembly only applies to a joint between two separate objects")
        if assembly not in between.MODES:
            raise InvalidOperationError(f"assembly must be one of {', '.join(between.MODES)}")
        if assembly == "aligned" and (j.owner_kind or j.kind) == "contact":
            raise InvalidOperationError("a fixed (linked) joint is never turned automatically; only a ball and socket can be aligned. Set the kind to ball first")
        j.assembly_json = {**(j.assembly_json or {}), "mode": assembly}
    if status is not None:
        if status not in STATUSES:
            raise InvalidOperationError(f"status must be one of {', '.join(STATUSES)}")
        j.status = status
        j.decided_at = datetime.now(timezone.utc) if status != "candidate" else None
    if clear_owner_kind:
        j.owner_kind = None
    elif owner_kind is not None:
        if owner_kind not in KINDS:
            raise InvalidOperationError(f"kind must be one of {', '.join(KINDS)}")
        if j.object_b_id is not None and owner_kind == "revolute":
            raise InvalidOperationError("a joint between two separate objects is a ball and socket or fixed (touching); a hinge needs an axis Forge only measures inside one object")
        j.owner_kind = None if owner_kind == j.kind else owner_kind
    if notes is not None:
        j.notes = notes.strip() or None
    if clear_limits:
        j.limit_min_deg = j.limit_max_deg = None
    elif limit_min_deg is not None or limit_max_deg is not None:
        lo = j.limit_min_deg if limit_min_deg is None else limit_min_deg
        hi = j.limit_max_deg if limit_max_deg is None else limit_max_deg
        for name, x in (("minimum", lo), ("maximum", hi)):
            if x is not None and (not math.isfinite(x) or abs(x) > kinematics.MAX_ANGLE_DEG):
                raise InvalidOperationError(f"range {name} must be between -{kinematics.MAX_ANGLE_DEG:g} and {kinematics.MAX_ANGLE_DEG:g} degrees")
        lo_c, hi_c = DEFAULT_LO if lo is None else lo, DEFAULT_HI if hi is None else hi
        if lo_c > 0 or hi_c < 0:
            raise InvalidOperationError("the range must include 0: the file's own (assembled) position is angle 0")
        if lo_c > hi_c:
            raise InvalidOperationError("range minimum is above its maximum")
        if (j.owner_kind or j.kind) == "contact":
            raise InvalidOperationError("a touching (contact) joint does not move, so it has no range; set the kind to hinge or ball first")
        j.limit_min_deg, j.limit_max_deg = lo, hi
    s.flush()
    return j


def _confirmed_by_object(s: Session, product_id: int) -> tuple[ProductModel, dict[int, list[ProductJoint]]]:
    m = _model(s, product_id)
    keep = {o["object_id"] for o in (m.objects_json or [])}
    by: dict[int, list[ProductJoint]] = {}
    for j in s.execute(select(ProductJoint).where(ProductJoint.product_model_id == m.id, ProductJoint.status == "confirmed", ProductJoint.object_b_id.is_(None))
                       .order_by(ProductJoint.object_id, ProductJoint.id)).scalars():
        if j.object_id in keep:
            by.setdefault(j.object_id, []).append(j)
    return m, by


def _confirmed_between(s: Session, m: ProductModel) -> list[ProductJoint]:
    keep = {o["object_id"] for o in (m.objects_json or [])}
    return [j for j in s.execute(select(ProductJoint).where(ProductJoint.product_model_id == m.id, ProductJoint.status == "confirmed",
                                                          ProductJoint.object_b_id.is_not(None)).order_by(ProductJoint.id)).scalars()
            if j.object_id in keep and j.object_b_id in keep and (j.evidence_json or {}).get("world")]


def _between_item(j: ProductJoint) -> dict[str, Any]:
    w = (j.evidence_json or {}).get("world") or {}
    kind = j.owner_kind or j.kind
    return {"joint_id": j.id, "ball_object": j.object_id, "socket_object": j.object_b_id, "kind": kind, "dof": 0 if kind == "contact" else 3,
            "state": "rigid" if kind == "contact" else "driven", "assembly": "printed" if kind == "contact" else ((j.assembly_json or {}).get("mode") or between.default_mode(w)),
            "misalign_deg": w.get("misalign_deg"), "limit": _limit_of(j), "ball_name": j.part_a_name, "socket_name": j.part_b_name,
            "centre_world": w.get("ball")}

def _structure(rows: list[ProductJoint], root: int | None) -> tuple[dict[str, Any], dict[int, str]]:
    names: dict[int, str] = {}
    for j in rows:
        names[j.part_a] = j.part_a_name or f"part {j.part_a}"
        names[j.part_b] = j.part_b_name or f"part {j.part_b}"
    js = [{"id": j.id, "kind": j.owner_kind or j.kind, "part_a": j.part_a, "part_b": j.part_b, "centre": j.centre_json, "axis": j.axis_json,
           "limit": _limit_of(j)} for j in rows]
    try:
        st = kinematics.build(sorted(names), js, root)
    except ValueError as exc:
        raise InvalidOperationError(str(exc)) from exc
    return st, names


def kinematic_summary(s: Session, product_id: int) -> dict[str, Any]:
    """Every object of the model that has confirmed joints, with its default joint tree (no pose). Only *confirmed* joints are used."""
    m, by = _confirmed_by_object(s, product_id)
    stale = False
    a = s.get(Asset, m.asset_id) if m.asset_id else None
    if a and m.asset_sha256 and a.sha256 and m.asset_sha256 != a.sha256:
        stale = True
    objs = []
    for oid, rows in by.items():
        st, names = _structure(rows, None)
        objs.append({"object_id": oid, "part_names": {str(k): v for k, v in names.items()}, **st})
    return {"product_id": product_id, "model_id": m.id, "objects": objs, "between": [_between_item(j) for j in _confirmed_between(s, m)], "stale_model": stale,
            "note": "Kinematic picture from the joints you confirmed: range limits only where you set them, no collision checks, not a physics simulation."}


def pose_object(s: Session, product_id: int, object_id: int, *, root_part: int | None = None, values: dict[int, Any] | None = None) -> dict[str, Any]:
    m, by = _confirmed_by_object(s, product_id)
    rows = by.get(object_id)
    if not rows:
        raise NotFoundError("this object has no confirmed joints; confirm some joints first")
    st, names = _structure(rows, root_part)
    try:
        used, clamped = kinematics.clamp_values(st, values)
        mats = kinematics.pose(st, used)
        for j in rows:                                  # inlaid shells move with the part they are printed into
            for k, host in ((j.evidence_json or {}).get("carries") or {}).items():
                if int(host) in mats:
                    mats[int(k)] = mats[int(host)]
    except ValueError as exc:
        raise InvalidOperationError(str(exc)) from exc
    return {"product_id": product_id, "object_id": object_id, "part_names": {str(k): v for k, v in names.items()}, **st,
            "matrices": {str(pid): kinematics.matrix12(M) for pid, M in mats.items()},
            "values_used": {str(k): v for k, v in used.items()}, "clamped": clamped}


def pose_between(s: Session, product_id: int, joint_id: int, *, angles: list[float] | None = None, mode: str | None = None) -> dict[str, Any]:
    """Where the SOCKET's object goes (a 4x4 in plate space, to be put in front of its plate matrix) when it sits on the ball and is turned by `angles`
    [x, y, z] degrees about the ball centre in the plate's fixed axes (D71). Only a confirmed joint can be posed; held inside the owner's range. The ball's
    object stays where it is on the plate. One level only: an object that is the socket of one joint is not moved again by another."""
    m = _model(s, product_id)
    j = s.get(ProductJoint, joint_id)
    if j is None or j.product_model_id != m.id or j.object_b_id is None:
        raise NotFoundError("no such joint between separate objects in this model")
    if j.status != "confirmed":
        raise InvalidOperationError("confirm the joint first; only confirmed joints are posed")
    world = (j.evidence_json or {}).get("world")
    if not world:
        raise InvalidOperationError("this joint has no plate positions; search for joints again")
    kind = j.owner_kind or j.kind
    # auto-rotation (turning the socket piece so its mouth faces the stem) belongs to ball-and-socket joints only; a fixed / linked (contact) joint
    # keeps the piece's printed orientation whatever mode is stored or asked for (D86)
    use_mode = "printed" if kind == "contact" else (mode or (j.assembly_json or {}).get("mode") or between.default_mode(world))
    ang = [0.0, 0.0, 0.0]
    clamped: list[dict[str, Any]] = []
    if kind != "contact" and angles is not None:
        if len(angles) != 3:
            raise InvalidOperationError("give three angles [x, y, z] in degrees")
        try:
            vals = [kinematics._angle(a, joint_id) for a in angles]
        except ValueError as exc:
            raise InvalidOperationError(str(exc)) from exc
        lim = _limit_of(j)
        ang = [min(max(v, lim[0]), lim[1]) if lim else v for v in vals]
        if ang != vals:
            clamped.append({"joint_id": joint_id, "asked": vals, "used": ang})
    try:
        P = between.pose_matrix(world, use_mode, ang)
    except ValueError as exc:
        raise InvalidOperationError(str(exc)) from exc
    return {"product_id": product_id, "joint_id": joint_id, "ball_object": j.object_id, "socket_object": j.object_b_id, "assembly": use_mode,
            "misalign_deg": world.get("misalign_deg"), "matrix": kinematics.matrix12(P), "angles_used": ang, "clamped": clamped, "kind": kind}


# ---------------------------------------------------------------------------------------------------- saved poses (D45)

def _pose_dict(p: ProductPose, live: dict[int, set[int]] | None = None) -> dict[str, Any]:
    ids = {int(k) for k in (p.values_json or {})}
    stale = live is not None and not ids <= live.get(p.object_id, set())
    return {"id": p.id, "object_id": p.object_id, "name": p.name, "root_part": p.root_part, "values": p.values_json or {}, "stale": stale,
            "updated_at": p.updated_at.isoformat() if p.updated_at else None}


def list_poses(s: Session, product_id: int) -> dict[str, Any]:
    m, by = _confirmed_by_object(s, product_id)
    live: dict[int, set[int]] = {}
    for oid, rows in by.items():
        st, _n = _structure(rows, None)
        live[oid] = {t["joint_id"] for g in st["groups"] for t in g["tree"] if t["state"] == "driven"}
    rows = s.scalars(select(ProductPose).where(ProductPose.product_model_id == m.id).order_by(ProductPose.object_id, ProductPose.name)).all()
    return {"product_id": product_id, "poses": [_pose_dict(p, live) for p in rows]}


def save_pose(s: Session, product_id: int, object_id: int, name: str, *, root_part: int | None, values: dict[int, Any]) -> dict[str, Any]:
    """Validate by posing (unknown joints, bad shapes), hold values inside the joints' ranges, then store under `name` (replaces the same name)."""
    name = (name or "").strip()
    if not name or len(name) > 120:
        raise InvalidOperationError("a pose needs a name (up to 120 characters)")
    out = pose_object(s, product_id, object_id, root_part=root_part, values=values)
    m = _model(s, product_id)
    row = s.scalar(select(ProductPose).where(ProductPose.product_model_id == m.id, ProductPose.object_id == object_id, ProductPose.name == name))
    if row is None:
        row = ProductPose(product_model_id=m.id, object_id=object_id, name=name)
        s.add(row)
    row.root_part = root_part
    row.values_json = {k: v for k, v in out["values_used"].items() if v not in (0, 0.0, [0, 0, 0], [0.0, 0.0, 0.0])}
    s.flush()
    return {**_pose_dict(row), "clamped": out["clamped"]}


def delete_pose(s: Session, pose_id: int) -> int:
    p = s.get(ProductPose, pose_id)
    if p is None:
        raise NotFoundError("pose not found")
    pid = s.get(ProductModel, p.product_model_id).product_id
    s.delete(p)
    s.flush()
    return pid


def suggest_loose(s: Session, cfg: AppConfig, registry: FormatRegistry, product_id: int) -> dict[str, Any]:
    """Suggest, per object of the model, which parts look loose (not in place inside another part); nothing is saved (DECISIONS D52)."""
    from app.services.assisted import nesting
    m = _model(s, product_id)
    a = s.get(Asset, m.asset_id) if m.asset_id else None
    if a is None:
        raise InvalidOperationError("the model's file is no longer in the library; choose the file again")
    if a.availability_status != "available":
        raise InvalidOperationError(f"{a.filename} is {a.availability_status}; scan again or choose another file")
    if m.asset_sha256 and a.sha256 and m.asset_sha256 != a.sha256:
        raise InvalidOperationError("the file has changed since the objects were chosen; open the product model and check them again")
    stream = None
    parts_info: dict[int, list[dict[str, Any]]] = {}
    try:
        stream, size = open_asset(cfg, registry, a)
        _kind, objs, placements, _w = geometry.load_objects(stream, (a.extension or "").lstrip("."), size, parts_out=parts_info)
    except geometry.SceneError as exc:
        raise InvalidOperationError(str(exc)) from exc
    except OSError as exc:
        raise InvalidOperationError(f"cannot read {a.filename}: {exc}") from exc
    finally:
        if stream is not None:
            stream.close()
    out: list[dict[str, Any]] = []
    for o in (m.objects_json or []):
        oid = o["object_id"]
        if oid not in objs:
            out.append({"object_id": oid, "skipped": "not readable in the file any more"})
            continue
        name, tris, _n = objs[oid]
        tris = geometry.printed_size(tris, geometry.first_matrices(placements).get(oid))        # gaps are measured at the size that is printed (D54)
        recs = [r for r in parts_info.get(oid, []) if not r["ignored"] and r["count"] > 0]
        if len(recs) < 2:
            out.append({"object_id": oid, "name": name, "skipped": "one solid part only (for a mesh made of separate shells, use the structure view)"})
            continue
        parts = {r["part_id"]: tris[r["start"]:r["start"] + r["count"]] for r in recs}
        res = nesting.analyse(parts, {r["part_id"]: (r["name"] or f"part {r['part_id']}") for r in recs})
        out.append({"object_id": oid, "name": name, "already_loose": o.get("loose_parts") or [], **res})
    return {"objects": out}


def structure(s: Session, cfg: AppConfig, registry: FormatRegistry, product_id: int) -> dict[str, Any]:
    """Per object of the model: cut it into separate shells (a chain, snake or mail is usually one mesh of loose links), then say how the
    shells are joined and in what order (D54). Read only; nothing is saved."""
    from app.services.assisted import shells as shell_mod, structure as structure_mod
    m = _model(s, product_id)
    a = s.get(Asset, m.asset_id) if m.asset_id else None
    if a is None:
        raise InvalidOperationError("the model's file is no longer in the library; choose the file again")
    if a.availability_status != "available":
        raise InvalidOperationError(f"{a.filename} is {a.availability_status}; scan again or choose another file")
    if m.asset_sha256 and a.sha256 and m.asset_sha256 != a.sha256:
        raise InvalidOperationError("the file has changed since the objects were chosen; open the product model and check them again")
    stream = None
    parts_info: dict[int, list[dict[str, Any]]] = {}
    try:
        stream, size = open_asset(cfg, registry, a)
        _kind, objs, placements, _w = geometry.load_objects(stream, (a.extension or "").lstrip("."), size, parts_out=parts_info)
    except geometry.SceneError as exc:
        raise InvalidOperationError(str(exc)) from exc
    except OSError as exc:
        raise InvalidOperationError(f"cannot read {a.filename}: {exc}") from exc
    finally:
        if stream is not None:
            stream.close()
    fm = geometry.first_matrices(placements)
    out: list[dict[str, Any]] = []
    for o in (m.objects_json or []):
        oid = o["object_id"]
        if oid not in objs:
            out.append({"object_id": oid, "skipped": "not readable in the file any more"})
            continue
        name, tris, _n = objs[oid]
        scale = geometry.uniform_scale(fm.get(oid))
        tris = geometry.printed_size(tris, fm.get(oid))
        recs = [r for r in parts_info.get(oid, []) if not r["ignored"] and r["count"] > 0] or [{"part_id": 1, "name": name, "start": 0, "count": len(tris)}]
        nodes: dict[int, Any] = {}
        names: dict[int, str] = {}
        for r in recs:
            if r.get("shell_of") is not None:          # the file loader already made this shell a part (D55)
                nodes[r["part_id"]] = tris[r["start"]:r["start"] + r["count"]]
                names[r["part_id"]] = r["name"]
                continue
            pieces = shell_mod.split_shells(tris[r["start"]:r["start"] + r["count"]])
            for k, piece in enumerate(pieces):
                nid = r["part_id"] * 10000 + k
                nodes[nid] = piece
                names[nid] = (r.get("name") or f"part {r['part_id']}") + (f" / shell {k + 1}" if len(pieces) > 1 else "")
        if len(nodes) > 400:
            out.append({"object_id": oid, "name": name, "skipped": f"{len(nodes)} separate shells; more than 400 is not analysed"})
            continue
        res = structure_mod.analyse_structure(nodes, names)
        res.update(object_id=oid, name=name, printed_scale=round(scale, 3) if scale else None)
        if scale is None or abs(scale - 1.0) > 0.01:
            res["notes"].append("this object is scaled on the plate; every distance here is at the printed size" if scale else "this object is stretched unevenly on the plate")
        out.append(res)
    return {"objects": out}
