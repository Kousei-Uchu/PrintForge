"""Decide what is on a plate: which objects are copies of each other, which product each belongs to, how many complete
sets of each product the plate makes, and what share of the plate's material each product accounts for.

Pure functions over a parsed Project and a catalogue of the user's *confirmed* product/file links, so every decision is
deterministic and explainable. Nothing is assumed silently: each assignment records how it was made (geometry, exact name,
close name, the job's own product, or the user's override), and anything weaker than geometry or an exact name makes the plate
"needs review". A user's confirmation (overrides) is keyed by the object's geometry signature, so it survives re-slicing.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from app.services.matching.scoring import tokens
from app.services.plates.project import PlateObject, Project

METHOD_STRENGTH = {"override": 4, "geometry": 3, "name_exact": 2, "name_close": 1, "job_asset": 0}
REQUIRED_TYPES = ("primary_model", "additional_component")


@dataclass
class Component:
    """One confirmed product <-> file link (what the user said a product is made of)."""
    product_id: int
    product_title: str
    asset_id: int
    asset_name: str
    relationship_type: str
    quantity: int = 1
    shape: PlateObject | None = None      # what the scanner measured for this file (None = unknown)


@dataclass
class Group:
    key: str
    objects: list[PlateObject]
    instances: int = 0
    scaled_instances: int = 0
    assignment: dict[str, Any] | None = None

    @property
    def rep(self) -> PlateObject:
        return self.objects[0]


def _norm_name(s: str) -> str:
    return " ".join(tokens(s))


def _stem(name: str) -> str:
    return name.rsplit(".", 1)[0] if "." in name else name


def _rel(a: float | None, b: float | None, tol: float) -> bool:
    return a is not None and b is not None and abs(a - b) <= tol * max(abs(a), abs(b), 1e-9)


def shape_match(a: PlateObject, b: PlateObject) -> bool:
    """Same geometry: triangle count, proportions and fill ratio agree. Scale-free, so it works when units are unknown."""
    if not a.size_mm or not b.size_mm or min(a.size_mm[2], b.size_mm[2]) <= 0:
        return False
    if a.triangles is not None and b.triangles is not None and abs(a.triangles - b.triangles) > max(2, 0.01 * max(a.triangles, b.triangles)):
        return False
    ra = (a.size_mm[0] / a.size_mm[2], a.size_mm[1] / a.size_mm[2])
    rb = (b.size_mm[0] / b.size_mm[2], b.size_mm[1] / b.size_mm[2])
    if not (_rel(ra[0], rb[0], 0.03) and _rel(ra[1], rb[1], 0.03)):
        return False
    fa, fb = a.fill_ratio, b.fill_ratio
    if fa is not None and fb is not None and not _rel(fa, fb, 0.04):
        return False
    if a.triangles is None and b.triangles is None and (fa is None or fb is None):
        return False                      # proportions alone are too weak to call two objects the same
    return True


def group_key(o: PlateObject) -> str:
    if o.size_mm and o.size_mm[2] > 0:
        r0, r1 = o.size_mm[0] / o.size_mm[2], o.size_mm[1] / o.size_mm[2]
        fr = o.fill_ratio
        return f"g:{o.triangles if o.triangles is not None else '?'}:{r0:.2f}:{r1:.2f}:{fr:.2f}" if fr is not None else \
            f"g:{o.triangles if o.triangles is not None else '?'}:{r0:.2f}:{r1:.2f}"
    return f"n:{_norm_name(o.name)}"


def name_strength(group_names: list[str], asset_name: str) -> str | None:
    a = _norm_name(_stem(asset_name))
    if not a:
        return None
    best = None
    for n in group_names:
        b = _norm_name(n)
        if not b:
            continue
        if a == b:
            return "name_exact"
        ta, tb = set(a.split()), set(b.split())
        if ta and tb and len(ta & tb) / len(ta | tb) >= 0.75:
            best = "name_close"
    return best


def build_groups(project: Project) -> tuple[list[Group], list[str]]:
    """Collapse the plate's instances into groups of identical objects. Skipped / non-printable instances are not counted."""
    warnings: list[str] = []
    per_object: dict[int, int] = {}
    scaled: dict[int, int] = {}
    excluded = 0
    for inst in project.instances:
        if not inst.printable or inst.skipped:
            excluded += 1
            continue
        per_object[inst.object_id] = per_object.get(inst.object_id, 0) + 1
        if abs(inst.scale - 1.0) > 0.01:
            scaled[inst.object_id] = scaled.get(inst.object_id, 0) + 1
    if excluded:
        warnings.append(f"{excluded} instance(s) are marked not printable or skipped and are not counted")
    groups: list[Group] = []
    for oid in sorted(per_object):
        o = project.objects.get(oid)
        if o is None:
            continue
        target = next((g for g in groups if shape_match(g.rep, o) and g.rep.size_mm is not None), None)
        if target is None and o.size_mm is None:
            target = next((g for g in groups if g.rep.size_mm is None and _norm_name(g.rep.name) == _norm_name(o.name)), None)
        if target is None:
            target = Group(key=group_key(o), objects=[])
            groups.append(target)
        target.objects.append(o)
        target.instances += per_object[oid]
        target.scaled_instances += scaled.get(oid, 0)
    seen: dict[str, int] = {}
    for g in groups:                      # two distinct groups can round to the same key: keep keys unique and stable
        n = seen.get(g.key, 0)
        seen[g.key] = n + 1
        if n:
            g.key = f"{g.key}#{n}"
    return groups, warnings


def _candidates(g: Group, catalog: list[Component]) -> list[tuple[Component, str]]:
    names = [o.name for o in g.objects]
    out = []
    for c in catalog:
        if c.shape is not None and shape_match(g.rep, c.shape):
            out.append((c, "geometry"))
            continue
        ns = name_strength(names, c.asset_name)
        if ns:
            out.append((c, ns))
    return out


def analyse(project: Project, catalog: list[Component], *, job_product_id: int | None = None, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    overrides = overrides or {}
    gov = overrides.get("groups", {})
    groups, warnings = build_groups(project)
    warnings = list(project.warnings) + warnings
    reasons: list[str] = []
    by_asset = {c.asset_id: c for c in catalog}
    products_titles = {c.product_id: c.product_title for c in catalog}

    # ---- assign each group of identical objects to a product component
    for g in groups:
        if g.key in gov:
            o = gov[g.key]
            pid, aid = o.get("product_id"), o.get("asset_id")
            g.assignment = {"product_id": pid, "asset_id": aid, "method": "override", "alternatives": []} if pid is not None else \
                {"product_id": None, "asset_id": None, "method": "override", "alternatives": [], "ignored": True}
            continue
        cands = _candidates(g, catalog)
        if not cands:
            if job_product_id is not None:
                g.assignment = {"product_id": job_product_id, "asset_id": None, "method": "job_asset", "alternatives": []}
            continue
        top = max(METHOD_STRENGTH[m] for _, m in cands)
        best = [(c, m) for c, m in cands if METHOD_STRENGTH[m] == top]
        prods = sorted({c.product_id for c, _ in best})
        alts = [{"product_id": c.product_id, "asset_id": c.asset_id, "method": m} for c, m in cands]
        if len(prods) == 1:
            pick = best[0][0]
            g.assignment = {"product_id": pick.product_id, "asset_id": pick.asset_id, "method": best[0][1], "alternatives": alts}
            if len({c.asset_id for c, _ in best if c.product_id == pick.product_id}) > 1:
                reasons.append(f"'{g.rep.name}' matches more than one file of {pick.product_title}")
                g.assignment["ambiguous"] = True
        elif job_product_id in prods:
            pick = next(c for c, _ in best if c.product_id == job_product_id)
            g.assignment = {"product_id": pick.product_id, "asset_id": pick.asset_id, "method": best[0][1], "alternatives": alts, "ambiguous": True}
            reasons.append(f"'{g.rep.name}' belongs to {len(prods)} products (a shared model); the job's product was used")
        else:
            g.assignment = None
            reasons.append(f"'{g.rep.name}' matches {len(prods)} different products; choose one")

    # ---- per product: complete sets
    products: dict[int, dict[str, Any]] = {}
    for g in groups:
        a = g.assignment
        if not a or a.get("product_id") is None:
            continue
        pid = a["product_id"]
        p = products.setdefault(pid, {"product_id": pid, "title": products_titles.get(pid), "groups": [], "unlabelled": 0})
        p["groups"].append(g.key)
        if a["asset_id"] is None:
            p["unlabelled"] += g.instances
    for pid, p in products.items():
        req: dict[int, Component] = {}
        for c in catalog:
            if c.product_id == pid and c.relationship_type in REQUIRED_TYPES:
                req.setdefault(c.asset_id, c)
        counts = {aid: 0 for aid in req}
        for g in groups:
            a = g.assignment
            if a and a.get("product_id") == pid and a["asset_id"] in counts:
                counts[a["asset_id"]] += g.instances
        comps = []
        if len(req) == 1 and p["unlabelled"]:
            counts[next(iter(req))] += p["unlabelled"]
            p["unlabelled"] = 0
        for aid, c in req.items():
            comps.append({"asset_id": aid, "name": c.asset_name, "relationship_type": c.relationship_type, "quantity_per_set": c.quantity,
                          "instances_on_plate": counts[aid]})
        p["components"] = comps
        sets_override = (overrides.get("sets") or {}).get(str(pid))
        if sets_override is not None:
            p["sets"], p["status"], p["sets_source"] = int(sets_override), "override", "user"
        elif not req:
            p["sets"], p["status"], p["sets_source"] = None, "no_required_components", "unknown"
            reasons.append(f"{p['title'] or pid} has no confirmed primary or component file, so the number of sets is unknown")
        elif p["unlabelled"]:
            p["sets"], p["status"], p["sets_source"] = None, "unlabelled_objects", "unknown"
            reasons.append(f"{p['title'] or pid} is made of several components and some objects could not be told apart")
        else:
            sets = min(c["instances_on_plate"] // c["quantity_per_set"] for c in comps)
            p["sets"], p["sets_source"] = sets, "counted"
            spare = [{"name": c["name"], "spare": c["instances_on_plate"] - sets * c["quantity_per_set"]} for c in comps
                     if c["instances_on_plate"] - sets * c["quantity_per_set"] > 0]
            missing = [c["name"] for c in comps if c["instances_on_plate"] == 0]
            p["spare"], p["missing"] = spare, missing
            p["status"] = "complete" if sets >= 1 and not spare else "spare_parts" if sets >= 1 else "incomplete"
            if p["status"] != "complete":
                reasons.append(f"{p['title'] or pid}: " + ("no complete set on this plate" if sets == 0 else "extra components left over after the complete sets"))

    # ---- share of the plate's material (by model volume; calculated, not measured per object)
    vols = [(g, (g.rep.volume_mm3 or 0) * g.instances if g.rep.volume_mm3 is not None else None) for g in groups]
    total = sum(v for _, v in vols if v is not None)
    known = all(v is not None for _, v in vols) and total > 0
    units_known = all(g.rep.units_known for g in groups)
    for pid, p in products.items():
        mine = sum(v for g, v in vols if v is not None and g.assignment and g.assignment.get("product_id") == pid)
        p["share"] = round(mine / total, 4) if known else None
        p["share_basis"] = "model volume (calculated; supports, purge and per-object time are not known)" if known else None
    if not known and len(products) > 1:
        warnings.append("object volumes are not all known, so material cannot be split between products on this plate")
    if any(g.scaled_instances for g in groups):
        warnings.append("some instances are scaled in the project; their size no longer matches the file they were made from")

    unassigned = [g.key for g in groups if g.assignment is None]
    if unassigned:
        reasons.append(f"{len(unassigned)} group(s) of objects are not matched to any product")
    weak = [g for g in groups if g.assignment and g.assignment["method"] in ("name_close", "job_asset")]
    if weak:
        reasons.append("some assignments rest on a close name or on the job's product alone")
    out_groups = []
    for g in groups:
        out_groups.append({"key": g.key, "names": sorted({o.name for o in g.objects}), "object_ids": [o.object_id for o in g.objects],
                           "instances": g.instances, "triangles": g.rep.triangles, "size_mm": g.rep.size_mm,
                           "volume_mm3_each": g.rep.volume_mm3, "units_known": g.rep.units_known, "assignment": g.assignment})
    return {
        "project_kind": project.kind, "groups": out_groups, "unassigned": unassigned,
        "plates": [{"index": i, "instances": sum(1 for x in project.instances if x.plate_index == i and x.printable and not x.skipped)}
                   for i in project.plate_indexes() if i in {x.plate_index for x in project.instances}],
        "products": sorted(products.values(), key=lambda p: p["product_id"]),
        "multi_product": len(products) > 1, "total_instances": sum(g.instances for g in groups),
        "units_known": units_known, "warnings": warnings, "review_reasons": sorted(set(reasons)),
        "needs_review": bool(reasons) and not overrides.get("confirmed"),
    }
