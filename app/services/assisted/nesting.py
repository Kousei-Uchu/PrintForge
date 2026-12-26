"""Which parts of an object sit inside each other without touching (DECISIONS D52).

A print-in-place joint (pin in a bore, ball in a socket, a link through a link) has one signature in the file's assembled pose: one part sits
inside the *closed-over* shape of the other (its convex hull, which fills every hole and socket) but a thin gap keeps their surfaces apart.
Parts with no such partner (nothing nested, nothing touching) are free standing: the file gives no reason to print them in place, so Forge
suggests them as *loose* parts. This is a heuristic, never a decision: the owner ticks what is really printed loose.

What it can and cannot tell (measured on the real Busy Bobcat, see DECISIONS D52):
- it finds exactly the pairs a print-in-place joint makes there, and the snap-on head has no nested partner and a 3.4 mm gap, so it is suggested;
- it cannot tell a snap fit from a print-in-place joint when the file seats the part and leaves a small gap: both look the same;
- the convex hull over-reaches for strongly concave parts, so a part lying in a hollow of another can be called nested although it is not enclosed;
- surfaces that touch (gap under `touch_mm`) are reported as "touching": a slicer fuses them into one solid, so that joint will not move.
Gaps come from surface samples, so they are accurate to about half the sample spacing.
"""
from __future__ import annotations

import itertools
from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy.spatial import ConvexHull, cKDTree

from app.services.assisted.joints import sample_surface


@dataclass
class NestingParams:
    spacing_mm: float = 0.3          # surface sample spacing
    touch_mm: float = 0.08           # closer than this: the surfaces touch (a slicer would fuse them)
    near_mm: float = 1.5             # a nested pair must have a gap smaller than this
    report_mm: float = 7.5           # pairs whose boxes are further apart than this are not compared or listed (counted as apart)
    min_inside: float = 0.02         # share of the other part's samples inside the hull for "nested"
    max_points_per_part: int = 120_000
    seed: int = 1


def _inside(points: np.ndarray, hull: ConvexHull | None) -> float:
    if hull is None or not len(points):
        return 0.0
    return float(np.mean(np.all(points @ hull.equations[:, :3].T + hull.equations[:, 3] <= 1e-6, axis=1)))


def analyse(parts: dict[int, np.ndarray], names: dict[int, str] | None = None, params: NestingParams | None = None) -> dict[str, Any]:
    """`parts` = {part_id: (n,3,3) triangles in one common space, mm}. Returns pairs, free-standing parts and the parts suggested as loose."""
    prm = params or NestingParams()
    names = names or {}
    rng = np.random.default_rng(prm.seed)
    ids = sorted(k for k in parts if len(parts[k]))
    coarse = params is None and len(ids) > 60
    if coarse:             # hundreds of shells (chainmail): only neighbours matter and the sampling can be coarser, or this takes minutes
        prm = NestingParams(spacing_mm=0.5, near_mm=prm.near_mm, report_mm=prm.near_mm, touch_mm=prm.touch_mm, min_inside=prm.min_inside, max_points_per_part=prm.max_points_per_part)
    pts = {k: sample_surface(parts[k], prm.spacing_mm, rng, prm.max_points_per_part)[0] for k in ids}
    trees = {k: cKDTree(pts[k]) for k in ids}
    hulls: dict[int, ConvexHull | None] = {}
    for k in ids:
        try:
            hulls[k] = ConvexHull(pts[k])
        except Exception:                      # flat or degenerate part: no hull to test against
            hulls[k] = None
    pairs: list[dict[str, Any]] = []
    boxes = {k: (pts[k].min(axis=0), pts[k].max(axis=0)) for k in ids}
    n_unlisted = 0
    for a, b in itertools.combinations(ids, 2):
        (alo, ahi), (blo, bhi) = boxes[a], boxes[b]
        if np.any(alo - prm.report_mm > bhi) or np.any(blo - prm.report_mm > ahi):
            n_unlisted += 1
            continue
        gap = float(min(trees[b].query(pts[a])[0].min(), trees[a].query(pts[b])[0].min()))
        b_in_a, a_in_b = _inside(pts[b], hulls[a]), _inside(pts[a], hulls[b])
        overlap = max(b_in_a, a_in_b)
        if gap < prm.touch_mm:
            cls = "touching"
        elif gap < prm.near_mm and overlap >= prm.min_inside:
            cls = "nested"
        elif gap < prm.near_mm:
            cls = "near"
        else:
            cls = "apart"
        pairs.append({"part_a": a, "part_b": b, "part_a_name": names.get(a), "part_b_name": names.get(b), "gap_mm": round(gap, 2),
                      "inside_share": round(overlap, 2), "class": cls})
    # groups of parts joined by a nested or touching pair: they print together in place
    parent = {k: k for k in ids}

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for p in pairs:
        if p["class"] in ("nested", "touching"):
            parent[find(p["part_a"])] = find(p["part_b"])
    groups: dict[int, list[int]] = {}
    for k in ids:
        groups.setdefault(find(k), []).append(k)
    ordered = sorted(groups.values(), key=lambda g: (-len(g), -float(sum(np.prod(np.ptp(pts[k], axis=0)) for k in g))))
    notes: list[str] = []
    suggest: list[int] = []
    if len(ordered) <= 1:
        if len(ids) > 1:
            notes.append("every part is connected to the others (nested or touching): nothing to suggest as loose")
    elif all(len(g) == 1 for g in ordered):
        notes.append("no part is nested in or touching another: this looks like an exploded layout, so nothing can be inferred")
    else:
        main = ordered[0]
        for g in ordered[1:]:
            if len(g) == 1:
                suggest.append(g[0])
            else:
                notes.append("parts " + ", ".join(names.get(k) or str(k) for k in g) + " form a second assembled group; Forge can only mark single parts as loose, so they stay with the main piece")
        notes.append(f"main assembled group: {', '.join(names.get(k) or str(k) for k in main)}")
    for p in pairs:
        if p["class"] == "touching":
            notes.append(f"{p['part_a_name'] or p['part_a']} and {p['part_b_name'] or p['part_b']} touch (gap about {p['gap_mm']} mm): a slicer fuses touching surfaces, so they will not move")
    if coarse:
        notes.append(f"{len(ids)} shells: sampled coarsely (0.5 mm), so gaps are accurate to about 0.25 mm and touching pairs can be missed")
    nearest = {k: min((p["gap_mm"] for p in pairs if k in (p["part_a"], p["part_b"])), default=None) for k in ids}
    return {"pairs": pairs, "pairs_apart_unlisted": n_unlisted, "suggest": sorted(suggest), "notes": notes,
            "parts": [{"part_id": k, "name": names.get(k), "group": next(i for i, g in enumerate(ordered) if k in g), "nearest_mm": nearest[k]} for k in ids]}
