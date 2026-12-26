"""Movement preview from confirmed joints (milestone 3, slice 3b). Pure numpy: no database, nothing modified.

What it is. The owner-confirmed joints between the parts of one object form a graph (parts are nodes, joints are edges). One part is the *root*
and stays where it is; every other part reached through joints is posed relative to its parent:

* revolute: rotates about the joint's axis through its centre (1 degree of freedom, an angle in degrees);
* spherical: rotates about the joint's centre by three angles in degrees, applied X then Y then Z in the object's own axes (3 degrees of freedom);
* contact: touching and rigid, so the child moves with its parent (0 degrees of freedom).

Joint centres and axes are in the object's rest (assembled) pose, so a child's world matrix is `parent_world @ T(c) R T(-c)`; that composes along a chain.

What it is NOT. It is a kinematic picture, not a physics simulation: range limits exist only where the owner set them on a joint (otherwise the sliders go to +-180 degrees; DECISIONS D45),
parts can pass through each other, and a joint set that forms a loop cannot be driven consistently, so a joint that closes a loop is left out and listed.
Parts that no confirmed joint reaches from the root form their own group and stay where they are. A joint the owner re-typed to a hinge that has no
axis cannot be driven (the detector only measures an axis for hinges); it is listed as `no_axis` and treated as rigid.
"""
from __future__ import annotations

import math
from collections import deque
from typing import Any

import numpy as np

MAX_ANGLE_DEG = 360.0
DEFAULT_RANGE_DEG = 180.0


def rotation_about_axis(axis: np.ndarray, degrees: float) -> np.ndarray:
    """Rodrigues rotation matrix (3x3) about a unit axis."""
    a = np.asarray(axis, float)
    n = float(np.linalg.norm(a))
    if n < 1e-12:
        return np.eye(3)
    a = a / n
    t = math.radians(degrees)
    K = np.array([[0, -a[2], a[1]], [a[2], 0, -a[0]], [-a[1], a[0], 0]])
    return np.eye(3) + math.sin(t) * K + (1 - math.cos(t)) * (K @ K)


def rotation_euler_xyz(degrees: list[float]) -> np.ndarray:
    """Rotate about X by degrees[0], then about Y by degrees[1], then about Z by degrees[2] (all in the fixed object axes)."""
    rx = rotation_about_axis(np.array([1.0, 0, 0]), degrees[0])
    ry = rotation_about_axis(np.array([0, 1.0, 0]), degrees[1])
    rz = rotation_about_axis(np.array([0, 0, 1.0]), degrees[2])
    return rz @ ry @ rx


def about_point(R: np.ndarray, centre: np.ndarray) -> np.ndarray:
    """4x4 matrix for rotation R about the point `centre`."""
    M = np.eye(4)
    M[:3, :3] = R
    M[:3, 3] = np.asarray(centre, float) - R @ np.asarray(centre, float)
    return M


def matrix12(M: np.ndarray) -> list[float]:
    """First three rows of a 4x4, row-major (same layout as the scene's instance matrices)."""
    return [round(float(x), 6) for x in M[:3, :].reshape(-1)]


def _default_root(nodes: list[int], degree: dict[int, int]) -> int:
    return sorted(nodes, key=lambda p: (-degree.get(p, 0), p))[0]


def build(part_ids: list[int], joints: list[dict[str, Any]], root: int | None = None) -> dict[str, Any]:
    """Arrange confirmed joints into trees. `joints` items: id, kind (effective), part_a, part_b, centre, axis (may be None).

    Returns {"groups": [{"root", "parts", "tree": [{joint_id, parent, child, kind, dof, state, axis, centre}]}], "loops": [joint ids],
    "warnings": [...], "root": the root of the group the caller asked about (or of the largest group)}. `root` that is not in any joint is an error.
    """
    parts = set(part_ids)
    usable = [j for j in joints if j["part_a"] in parts and j["part_b"] in parts and j["part_a"] != j["part_b"] and j.get("centre")]
    adj: dict[int, list[tuple[int, dict[str, Any]]]] = {}
    for j in usable:
        adj.setdefault(j["part_a"], []).append((j["part_b"], j))
        adj.setdefault(j["part_b"], []).append((j["part_a"], j))
    degree = {p: len(v) for p, v in adj.items()}
    if root is not None and root not in adj:
        raise ValueError(f"part {root} is not connected by any confirmed joint")

    seen: set[int] = set()
    comps: list[list[int]] = []
    for p in sorted(adj):
        if p in seen:
            continue
        comp, dq = [], deque([p])
        seen.add(p)
        while dq:
            x = dq.popleft()
            comp.append(x)
            for y, _j in adj[x]:
                if y not in seen:
                    seen.add(y)
                    dq.append(y)
        comps.append(sorted(comp))
    comps.sort(key=lambda c: (-len(c), c[0]))

    warnings: list[str] = []
    groups: list[dict[str, Any]] = []
    used: set[int] = set()
    loops: list[int] = []
    for comp in comps:
        r = root if (root is not None and root in comp) else _default_root(comp, degree)
        order, tree, visited = [r], [], {r}
        dq = deque([r])
        while dq:
            x = dq.popleft()
            for y, j in sorted(adj[x], key=lambda t: (t[0], t[1]["id"])):
                if j["id"] in used:
                    continue
                if y in visited:
                    # a second route to a part already reached: this joint closes a loop and cannot be driven independently
                    used.add(j["id"])
                    loops.append(j["id"])
                    continue
                used.add(j["id"])
                visited.add(y)
                order.append(y)
                kind = j["kind"]
                state = "driven"
                if kind == "revolute" and not j.get("axis"):
                    state, kind_dof = "no_axis", 0
                else:
                    kind_dof = {"revolute": 1, "spherical": 3}.get(kind, 0)
                if kind == "contact":
                    state = "rigid"
                tree.append({"joint_id": j["id"], "parent": x, "child": y, "kind": kind, "dof": kind_dof, "state": state,
                             "axis": j.get("axis"), "centre": j["centre"], "limit": j.get("limit")})
                dq.append(y)
        groups.append({"root": r, "parts": sorted(order), "tree": tree})
    if loops:
        warnings.append(f"joint(s) {sorted(loops)} close a loop between parts that are already connected; they are left out of the movement preview")
    no_axis = [t["joint_id"] for g in groups for t in g["tree"] if t["state"] == "no_axis"]
    if no_axis:
        warnings.append(f"joint(s) {sorted(no_axis)} are typed as hinges but have no measured axis (only the detector's own hinge guesses have one); treated as rigid")
    if len(groups) > 1:
        warnings.append(f"{len(groups)} separate groups: parts not joined to the root by confirmed joints stay where they are")
    main = groups[0] if groups else None
    return {"groups": groups, "loops": sorted(loops), "warnings": warnings, "root": (root if root is not None else (main["root"] if main else None)),
            "dof": sum(t["dof"] for g in groups for t in g["tree"])}


def pose(structure: dict[str, Any], values: dict[int, Any] | None) -> dict[int, np.ndarray]:
    """World matrices (4x4, rest pose to posed) for every part in `structure`, from joint values.

    A revolute value is one number (degrees); a spherical value is three numbers [x, y, z] in degrees. Missing values mean 0. Unknown joint ids,
    wrong shapes, non-finite numbers and angles beyond +-360 degrees raise ValueError.
    """
    values = values or {}
    known = {t["joint_id"]: t for g in structure["groups"] for t in g["tree"]}
    for jid in values:
        if jid not in known:
            raise ValueError(f"joint {jid} is not a driven joint of this object")
    out: dict[int, np.ndarray] = {}
    for g in structure["groups"]:
        out[g["root"]] = np.eye(4)
        for t in g["tree"]:
            v = values.get(t["joint_id"])
            J = np.eye(4)
            if t["state"] == "driven" and v is not None:
                if t["kind"] == "revolute":
                    if isinstance(v, (list, tuple)):
                        raise ValueError(f"joint {t['joint_id']} is a hinge: give one angle in degrees")
                    ang = _angle(v, t["joint_id"])
                    J = about_point(rotation_about_axis(np.asarray(t["axis"], float), ang), np.asarray(t["centre"], float))
                elif t["kind"] == "spherical":
                    if not isinstance(v, (list, tuple)) or len(v) != 3:
                        raise ValueError(f"joint {t['joint_id']} is a ball joint: give three angles [x, y, z] in degrees")
                    J = about_point(rotation_euler_xyz([_angle(a, t["joint_id"]) for a in v]), np.asarray(t["centre"], float))
            out[t["child"]] = out[t["parent"]] @ J
    return out


def clamp_values(structure: dict[str, Any], values: dict[int, Any] | None) -> tuple[dict[int, Any], list[dict[str, Any]]]:
    """Values with every angle held inside its joint's owner-set range [min, max] degrees (a ball joint: each of the three angles). Returns
    (values, clamped) where `clamped` lists {joint_id, asked, used} for each value that had to move. Joints with no limit are untouched; shapes
    and non-finite numbers are left for `pose` to reject."""
    out: dict[int, Any] = {}
    clamped: list[dict[str, Any]] = []
    limits = {t["joint_id"]: t.get("limit") for g in structure["groups"] for t in g["tree"]}
    for jid, v in (values or {}).items():
        lim = limits.get(jid)
        if not lim:
            out[jid] = v
            continue
        lo, hi = lim

        def one(x: Any) -> Any:
            try:
                f = float(x)
            except (TypeError, ValueError):
                return x
            return min(max(f, lo), hi) if math.isfinite(f) else x
        used = [one(x) for x in v] if isinstance(v, (list, tuple)) else one(v)
        if used != v and not (isinstance(v, (list, tuple)) and list(v) == list(used)):
            clamped.append({"joint_id": jid, "asked": v, "used": used})
        out[jid] = used
    return out, clamped


def _angle(v: Any, jid: int) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"joint {jid}: angle must be a number") from exc
    if not math.isfinite(x) or abs(x) > MAX_ANGLE_DEG:
        raise ValueError(f"joint {jid}: angle must be between -{MAX_ANGLE_DEG:g} and {MAX_ANGLE_DEG:g} degrees")
    return x
