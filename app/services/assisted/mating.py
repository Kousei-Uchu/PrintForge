"""Ball-and-socket pairs between SEPARATE objects (D70; stored, confirmed and posed from D71). Print-and-snap models lay the pieces apart on the plate, so contact cannot find
these joints; this matches shapes instead: a hollow (concave) spherical patch on one object and a ball (convex patch) of nearly the same radius on
the other. Meshes must have outward normals. Lengths are in mm of the printed object."""
from __future__ import annotations

from typing import Any

import numpy as np

from . import joints

RADII = np.arange(2.0, 10.01, 0.25)
MAX_CLEARANCE_MM = 0.6


def _directions(n: int = 100) -> np.ndarray:
    i = np.arange(n) + 0.5
    z = 1 - 2 * i / n
    a = i * np.pi * (3 - 5 ** 0.5)
    r = np.sqrt(1 - z * z)
    return np.c_[r * np.cos(a), r * np.sin(a), z]


DIRS = _directions()
FINE = _directions(1500)
GAP_COS = float(np.cos(np.radians(8.0)))


def open_side(u: np.ndarray) -> np.ndarray | None:
    """Direction from a sphere's centre toward the part of the sphere with no surface (a ball's stem, a socket's mouth): the centroid of the
    directions no surface point lies within 8 degrees of. None when no clear gap (a full sphere) or the surface is too sparse to tell."""
    sub = u[::max(1, len(u) // 3000)]
    gap = FINE[(FINE @ sub.T).max(axis=1) < GAP_COS]
    if len(gap) < 3:
        return None
    v = gap.mean(axis=0)
    n = float(np.linalg.norm(v))
    return v / n if n > 1e-6 else None


def spheres(P: np.ndarray, N: np.ndarray, sign: int, *, keep: int = 4) -> list[dict[str, Any]]:
    """Spherical patches in surface samples (P points, N unit normals). sign=+1: balls, -1: sockets. Each sample votes for the centre it
    would have at each radius; strong cells are then checked for how much of a sphere's surface really lies there."""
    found: list[dict[str, Any]] = []
    for r in RADII:
        C = P - sign * r * N
        cells, inv, count = np.unique(np.round(C / 0.4).astype(np.int64), axis=0, return_inverse=True, return_counts=True)
        for i in np.argsort(-count)[:6]:
            if count[i] < 60:
                break
            c = C[inv.ravel() == i].mean(axis=0)
            d = P - c
            dist = np.linalg.norm(d, axis=1)
            near = np.abs(dist - r) < 0.15
            u = d[near] / dist[near, None]
            u = u[sign * np.einsum("ij,ij->i", u, N[near]) > 0.96]
            if len(u) < 150:
                continue
            cover = float(((DIRS @ u[::max(1, len(u) // 1500)].T).max(axis=1) > 0.97).mean())
            if cover >= 0.3:
                found.append({"centre": c, "radius": float(r), "cover": cover, "points": int(len(u)), "open_dir": open_side(u)})
    found.sort(key=lambda f: -f["cover"] * min(1.0, f["points"] / 800))
    out: list[dict[str, Any]] = []
    for f in found:
        if all(np.linalg.norm(f["centre"] - g["centre"]) > 0.6 * g["radius"] for g in out):
            out.append(f)
    return out[:keep]


def ball_sockets(objects: dict[int, np.ndarray], scales: dict[int, float] | None = None) -> list[dict[str, Any]]:
    """objects = {object_id: (n,3,3)} of DIFFERENT shapes. Best ball-and-socket per pair of objects; centres are in each file object's own units."""
    scales = scales or {}
    rng = np.random.default_rng(1)
    shapes = {}
    for oid, tris in objects.items():
        k = scales.get(oid, 1.0)
        P, N = joints.sample_surface(tris * k, 0.3, rng, 120_000)
        shapes[oid] = (spheres(P, N, +1, keep=8), spheres(P, N, -1))
    out = []
    for a in objects:
        for b in objects:
            if a == b:
                continue
            best = None
            for s in shapes[b][1]:                                   # sockets in b
                for ball in shapes[a][0]:                            # balls on a
                    gap = s["radius"] - ball["radius"]
                    if -0.01 <= gap <= MAX_CLEARANCE_MM:
                        score = min(s["cover"], ball["cover"]) * (1 - gap / 2)
                        if best is None or score > best["confidence"]:
                            best = {"ball_object": a, "socket_object": b, "confidence": float(score), "ball_radius_mm": ball["radius"],
                                    "socket_radius_mm": s["radius"], "ball_centre": (ball["centre"] / scales.get(a, 1.0)).round(3).tolist(),
                                    "socket_centre": (s["centre"] / scales.get(b, 1.0)).round(3).tolist(),
                                    "ball_dir": None if ball["open_dir"] is None else ball["open_dir"].round(4).tolist(),
                                    "socket_dir": None if s["open_dir"] is None else s["open_dir"].round(4).tolist()}
            if best:
                out.append(best)
    return sorted(out, key=lambda j: -j["confidence"])
