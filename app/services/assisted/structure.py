"""The structure of an object made of shells: which pieces are joined to which, and in what order (DECISIONS D54).

Every shell is a node. Two shells are joined when they sit inside each other without touching (nested) or touch (see `nesting`).
The result says, per connected group, whether it is a single piece, a chain (a path), a tree (branches, no loops) or a mesh (loops, like
chainmail), gives a stable order (breadth first from a root) with each shell's parent, and probes a few joined pairs with the joint detector
to say what kind of joint they look like. Heuristic: an order, a root and a joint kind are suggestions, never decisions.
"""
from __future__ import annotations

from collections import deque
from typing import Any

import numpy as np

from app.services.assisted import joints, nesting

PROBE_PAIRS = 8


def analyse_structure(nodes: dict[int, np.ndarray], names: dict[int, str] | None = None, *, probe: int = PROBE_PAIRS) -> dict[str, Any]:
    names = names or {}
    nest = nesting.analyse(nodes, names)
    ids = sorted(k for k in nodes if len(nodes[k]))
    adj: dict[int, set[int]] = {k: set() for k in ids}
    for p in nest["pairs"]:
        if p["class"] in ("nested", "touching"):
            adj[p["part_a"]].add(p["part_b"])
            adj[p["part_b"]].add(p["part_a"])
    vol = {k: float(np.prod(np.ptp(nodes[k].reshape(-1, 3), axis=0))) for k in ids}
    share = {frozenset((p["part_a"], p["part_b"])): p["inside_share"] for p in nest["pairs"]}
    # small shells that sit inside a much bigger neighbour (eyes, inner pins, a ball in a cavity) are attachments: they would turn a chain into a loop
    host: dict[int, int] = {}
    for k in ids:
        bigger = [n for n in adj[k] if vol[k] <= 0.25 * vol[n] and share.get(frozenset((k, n)), 0.0) >= 0.4]
        if bigger and len(adj[k]) <= 3:
            host[k] = max(bigger, key=lambda n: vol[n])
    core = {k: {n for n in adj[k] if n not in host and k not in host} for k in ids if k not in host}
    seen: set[int] = set()
    groups: list[dict[str, Any]] = []
    for start in sorted(core, key=lambda k: -vol[k]):
        if start in seen:
            continue
        comp, queue = [], deque([start])
        seen.add(start)
        while queue:
            x = queue.popleft()
            comp.append(x)
            for y in sorted(core[x]):
                if y not in seen:
                    seen.add(y)
                    queue.append(y)
        edges = sum(len(core[k]) for k in comp) // 2
        degs = [len(core[k]) for k in comp]
        if len(comp) == 1:
            topo = "single"
        elif edges == len(comp) - 1 and max(degs) <= 2:
            topo = "chain"
        elif edges == len(comp) - 1:
            topo = "tree"
        else:
            topo = "mesh"
        # root: a chain starts at an end (the bigger end), anything else at the least connected, biggest shell
        ends = [k for k in comp if len(core[k]) <= 1] or comp
        root = max(ends, key=lambda k: (vol[k], -k)) if topo in ("chain", "tree") else min(comp, key=lambda k: (len(core[k]), -vol[k], k))
        parent: dict[int, int | None] = {root: None}
        depth = {root: 0}
        order, queue = [], deque([root])
        while queue:
            x = queue.popleft()
            order.append(x)
            for y in sorted(core[x]):
                if y not in parent:
                    parent[y], depth[y] = x, depth[x] + 1
                    queue.append(y)
        mine = [{"node": k, "host": h} for k, h in sorted(host.items()) if h in comp]
        groups.append({"topology": topo, "size": len(comp), "joined_pairs": edges, "root": root, "order": order,
                       "parent": {str(k): v for k, v in parent.items()}, "attachments": mine,
                       "links_per_piece": {"min": min(degs), "max": max(degs), "mean": round(float(np.mean(degs)), 1)}})
    # what do a few joined pairs look like to the joint detector (kind, clearance)? Spread the probe over the pairs, not the first few.
    joined = [p for p in nest["pairs"] if p["class"] == "nested"]
    step = max(1, len(joined) // probe) if joined and probe > 0 else 1
    kinds: dict[str, int] = {}
    clearances: list[float] = []
    probed = 0
    for p in (joined[::step][:probe] if probe > 0 else []):
        a, b = p["part_a"], p["part_b"]
        res = joints.detect_joints({a: nodes[a], b: nodes[b]}, names, object_id=0)
        probed += 1
        best = max(res["joints"], key=lambda j: j["confidence"], default=None)
        kind = best["kind"] if best else "none found"
        kinds[kind] = kinds.get(kind, 0) + 1
        if best and best.get("clearance_mm") is not None:
            clearances.append(float(best["clearance_mm"]))
    notes = [n for n in nest["notes"] if not n.startswith("main assembled group") and " touch (gap" not in n]
    core_touch = [p for p in nest["pairs"] if p["class"] == "touching" and p["part_a"] not in host and p["part_b"] not in host]
    for p in core_touch:
        notes.append(f"{p['part_a_name'] or p['part_a']} and {p['part_b_name'] or p['part_b']} touch (gap about {p['gap_mm']} mm): a slicer fuses touching surfaces, so that joint will not move")
    if host:
        notes.append(f"{len(host)} small piece(s) sit inside or against a bigger one (eyes, colour pieces or inner pins): they are treated as attachments, not links of the chain")
    if any(g["topology"] == "mesh" for g in groups):
        notes.append("loops found (like chainmail): the order is a spanning order from one corner; every link is joined to several neighbours")
    return {"shells": len(ids), "groups": groups, "pairs_joined": len(joined), "pairs_touching": len(core_touch), "touching_pairs": core_touch[:10],
            "free_standing": nest["suggest"], "joint_probe": {"probed": probed, "kinds": kinds,
                                                             "clearance_mm": {"min": round(min(clearances), 2), "max": round(max(clearances), 2)} if clearances else None},
            "names": {str(k): names.get(k) for k in ids}, "notes": notes}
