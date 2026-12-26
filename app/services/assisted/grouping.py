"""Grouping what is in a model file so the owner does not face one row per copy (DECISIONS D67).

A production plate often holds the same object many times (13 bodies and 13 heads for 13 sets), and one object can be cut into dozens of
shells. This module only reads the scene that geometry.read_scene made and says: which objects are identical copies (same name, size,
triangle count and part layout), what each plate holds, what a sensible product set looks like, and how an object's parts fold up
(shells into one line with a count, holes listed apart). Nothing here is saved or decided for the owner; it is a suggestion."""
from __future__ import annotations

import re
from typing import Any

_SHELL = re.compile(r"^(?P<base>.*?)\s*/\s*shell\s+\d+$", re.I)


def _sig(o: dict[str, Any]) -> tuple:
    parts = o.get("parts") or []
    return (o.get("name"), o.get("triangles"), tuple(round(float(x), 1) for x in (o.get("size_mm") or [])), len(parts),
            tuple(sorted((p.get("triangles") or 0) for p in parts)))


def summarise_parts(o: dict[str, Any]) -> dict[str, Any]:
    """Fold an object's parts: shells of one source mesh become one line with a count; holes (negative parts) are listed apart."""
    shells: dict[str, list[int]] = {}
    other: list[dict[str, Any]] = []
    negative: list[str] = []
    for p in o.get("parts") or []:
        if p.get("subtype") == "negative_part":
            negative.append(p.get("name") or f"hole {p['part_id']}")
            continue
        m = _SHELL.match(p.get("name") or "")
        if m:
            shells.setdefault(m.group("base") or "mesh", []).append(p["part_id"])
        else:
            other.append({"part_id": p["part_id"], "name": p.get("name"), "ignored": bool(p.get("ignored"))})
    return {"shells": [{"base": b, "count": len(ids), "part_ids": ids} for b, ids in shells.items()], "other": other, "negative": negative}


def group_scene(sc: dict[str, Any]) -> dict[str, Any]:
    """{"groups": [...], "plates": [...]} for a scene from geometry.read_scene.
    group = {key, name, object_ids (lowest first = the representative), count, plates {plate: copies}, size_mm, parts: summary}
    plate  = {plate, groups: [{key, copies}], suggestion: [{object_id, name, quantity}], note}"""
    objs = {o["object_id"]: o for o in sc.get("objects", [])}
    buckets: dict[tuple, list[int]] = {}
    for oid in sorted(objs):
        buckets.setdefault(_sig(objs[oid]), []).append(oid)
    inst_plate: dict[int, list[int | None]] = {}
    for i in sc.get("instances", []):
        inst_plate.setdefault(i["object_id"], []).append(i.get("plate"))
    groups = []
    key_of: dict[int, str] = {}
    for n, (_sig_, ids) in enumerate(sorted(buckets.items(), key=lambda kv: kv[1][0]), 1):
        key = f"g{n}"
        for oid in ids:
            key_of[oid] = key
        plates: dict[str, int] = {}
        for oid in ids:
            for pl in inst_plate.get(oid, []):
                plates[str(pl)] = plates.get(str(pl), 0) + 1
        rep = objs[ids[0]]
        groups.append({"key": key, "name": rep.get("name"), "object_ids": ids, "count": len(ids), "plates": plates, "size_mm": rep.get("size_mm"),
                       "triangles": rep.get("triangles"), "parts": summarise_parts(rep), "decimated": bool(rep.get("decimated"))})
    by_key = {g["key"]: g for g in groups}
    plates_out = []
    for pl in sorted({p for ps in inst_plate.values() for p in ps if p is not None}):
        keys: dict[str, int] = {}
        for oid, ps in inst_plate.items():
            n = sum(1 for p in ps if p == pl)
            if n:
                keys[key_of[oid]] = keys.get(key_of[oid], 0) + n
        items = [{"object_id": by_key[k]["object_ids"][0], "name": by_key[k]["name"], "quantity": 1, "copies": c} for k, c in sorted(keys.items())]
        sets = min((c for c in keys.values()), default=0)
        even = len(set(keys.values())) == 1
        if len(items) == 1 and items[0]["copies"] == 1:
            note = f"one object ({items[0]['name']}); it is one product on its own"
        elif even:
            note = f"{sets} identical set(s) of {len(items)} different object(s); one set is one product"
        else:
            note = "the counts differ between the objects (" + ", ".join(f"{i['copies']} x {i['name']}" for i in items) + "), so check that this really is one product"
        plates_out.append({"plate": pl, "groups": [{"key": k, "copies": c} for k, c in sorted(keys.items())], "suggestion": items, "sets": sets if even else None, "note": note})
    return {"groups": groups, "plates": plates_out}
