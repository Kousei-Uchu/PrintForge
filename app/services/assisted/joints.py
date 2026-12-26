"""Joint candidates between the parts of one object (milestone 3, slice 3a). Pure geometry: numpy + scipy, no database, nothing modified.

What it does. For every pair of parts that come within `contact_radius_mm` of each other it samples both surfaces, collects the
near-contact region, splits that into connected clusters, and tests each cluster against two simple hypotheses:

* revolute (a pin in a bore, an axle in a sleeve, a print-in-place hinge): the surface normals of a cylinder all lie in one plane, which
  gives the axis. Around that axis one part has a surface at radius r_a and the other at radius r_b, a little apart (the clearance).
* spherical (ball in socket): one sphere centre such that surface points of both parts sit at two nearby radii, with normals pointing
  along the radius and spanning all three dimensions.

It reports *candidates*, ranked by a confidence that is a heuristic score and NOT a probability. The owner confirms or corrects every one
(spec: "highlights any joints it thinks connect ... I can then click to select"). What it cannot do yet: prismatic (sliding) joints, chains
and chainmail as a family, pin-and-slot split links, range-of-motion limits. A contact cluster that is large but fits neither hypothesis
is returned as kind "contact" so the owner can still tag it.

Tuned on exactly one real file (the Busy Bobcat, DECISIONS D39); thresholds are named in `JointParams` so they are easy to move.
Sampling is random but seeded, so the same file gives the same candidates.
"""
from __future__ import annotations

import hashlib
import itertools
from dataclasses import asdict, dataclass
from typing import Any

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree


@dataclass
class JointParams:
    spacing_mm: float = 0.25          # surface sample spacing (smaller = slower, finer)
    contact_radius_mm: float = 0.8    # a surface point counts as "in contact" if the other part has a point this close
    cluster_link_mm: float = 1.2      # contact points closer than this belong to one cluster
    min_cluster_points: int = 40
    min_pair_points: int = 20
    radius_peak_width_mm: float = 0.15
    max_radius_diff_mm: float = 1.2   # pin radius vs bore radius: bigger gap than this is not one joint
    min_peak_fraction: float = 0.05
    min_confidence: float = 0.25      # below this a cluster is reported as plain "contact"
    max_points_per_part: int = 400_000
    overlay_points: int = 160
    seed: int = 1


def _unit(v: np.ndarray) -> np.ndarray:
    n = float(np.linalg.norm(v))
    return v / n if n > 1e-12 else v


def _canonical_axis(ax: np.ndarray) -> np.ndarray:
    ax = _unit(ax)
    k = int(np.argmax(np.abs(ax) > 1e-6))
    return -ax if ax[k] < 0 else ax


def sample_surface(tris: np.ndarray, spacing: float, rng: np.random.Generator, max_points: int) -> tuple[np.ndarray, np.ndarray]:
    """Random points on the triangles (about one per spacing^2 of area) with each point's triangle normal."""
    a, b, c = tris[:, 0], tris[:, 1], tris[:, 2]
    n = np.cross(b - a, c - a)
    norm = np.linalg.norm(n, axis=1)
    area = norm / 2
    nn = n / np.maximum(norm[:, None], 1e-12)
    total = float(area.sum())
    spacing = max(spacing, float(np.sqrt(total / max_points))) if total > 0 else spacing
    lam = area / (spacing ** 2)
    cnt = np.floor(lam).astype(int) + (rng.random(len(tris)) < (lam - np.floor(lam)))
    idx = np.repeat(np.arange(len(tris)), cnt)
    r1 = np.sqrt(rng.random(len(idx)))
    r2 = rng.random(len(idx))
    pts = a[idx] * (1 - r1)[:, None] + b[idx] * (r1 * (1 - r2))[:, None] + c[idx] * (r1 * r2)[:, None]
    return pts, nn[idx]


def _trimmed_circle(q: np.ndarray, iters: int = 5, keep: float = 0.7) -> tuple[np.ndarray, float]:
    m = np.ones(len(q), bool)
    cc, r = np.zeros(2), 0.0
    for _ in range(iters):
        A = np.c_[2 * q[m], np.ones(int(m.sum()))]
        b = (q[m] ** 2).sum(1)
        x, *_ = np.linalg.lstsq(A, b, rcond=None)
        cc = x[:2]
        r = float(np.sqrt(max(x[2] + cc @ cc, 0)))
        res = np.abs(np.linalg.norm(q - cc, axis=1) - r)
        m = res <= np.quantile(res, keep)
    return cc, r


def _trimmed_sphere(P: np.ndarray, iters: int = 5, keep: float = 0.7) -> tuple[np.ndarray, float]:
    m = np.ones(len(P), bool)
    c, r = np.zeros(3), 0.0
    for _ in range(iters):
        A = np.c_[2 * P[m], np.ones(int(m.sum()))]
        b = (P[m] ** 2).sum(1)
        x, *_ = np.linalg.lstsq(A, b, rcond=None)
        c = x[:3]
        r = float(np.sqrt(max(x[3] + c @ c, 0)))
        res = np.abs(np.linalg.norm(P - c, axis=1) - r)
        m = res <= np.quantile(res, keep)
    return c, r


def _peaks(rad: np.ndarray, lo: float = 0.2, hi: float = 20.0, bw: float = 0.06, top: int = 3, width: float = 0.15) -> list[tuple[float, float]]:
    """Up to `top` radius peaks as (radius, fraction of points within `width` of it)."""
    if len(rad) < 10:
        return []
    bins = np.arange(lo, hi + bw, bw)
    h, _ = np.histogram(rad, bins)
    hs = np.convolve(h, [1, 2, 1], "same").astype(float)
    out: list[tuple[float, float]] = []
    for _ in range(top):
        k = int(hs.argmax())
        if hs[k] <= 0:
            break
        rc = float(bins[k] + bw / 2)
        out.append((rc, float((np.abs(rad - rc) < width).mean())))
        hs[max(0, k - 4):k + 5] = 0
    return out


def _best_pair(pa: list[tuple[float, float]], pb: list[tuple[float, float]], prm: JointParams) -> tuple[float, float, float, float] | None:
    best, best_score = None, -1.0
    for ra, fa in pa:
        for rb, fb in pb:
            d = abs(ra - rb)
            if d <= prm.max_radius_diff_mm and fa >= prm.min_peak_fraction and fb >= prm.min_peak_fraction:
                score = min(fa, fb) - 0.05 * d
                if score > best_score:
                    best, best_score = (ra, rb, fa, fb), score
    return best


def _planarity(N: np.ndarray) -> float:
    """Smallest / middle eigenvalue of N^T N: about 0 when the normals lie in one plane (a cylinder), large when they span 3D (a ball)."""
    if len(N) < 3:
        return 0.0
    w = np.linalg.eigvalsh(N.T @ N)
    return float(w[0] / max(w[1], 1e-9))


def _fit_revolute(P: np.ndarray, N: np.ndarray, side: np.ndarray, prm: JointParams) -> dict[str, Any] | None:
    """Best hinge fit over several starting axes: the flattest direction of the normals misses pins whose contact patch has many other faces,
    so the contact cloud's own principal directions are tried too (D70)."""
    seeds = [np.linalg.eigh(N.T @ N)[1][:, 0], *np.linalg.eigh(np.cov(P.T))[1].T]
    fits = [f for f in (_fit_revolute_from(P, N, side, prm, a) for a in seeds) if f is not None]
    return max(fits, key=_revolute_confidence, default=None)


def _fit_revolute_from(P: np.ndarray, N: np.ndarray, side: np.ndarray, prm: JointParams, ax: np.ndarray) -> dict[str, Any] | None:
    for _ in range(2):
        s = np.abs(N @ ax) < 0.25
        if s.sum() >= 30:
            _w2, v2 = np.linalg.eigh(N[s].T @ N[s])
            ax = v2[:, 0]
    s = np.abs(N @ ax) < 0.25
    if s.sum() < 30:
        return None
    u = np.cross(ax, [1.0, 0.0, 0.0])
    if np.linalg.norm(u) < 1e-3:
        u = np.cross(ax, [0.0, 1.0, 0.0])
    u = _unit(u)
    vv = np.cross(ax, u)
    q = np.c_[P[s] @ u, P[s] @ vv]
    cc, _r = _trimmed_circle(q)
    rad = np.linalg.norm(q - cc, axis=1)
    sd = side[s]
    bp = _best_pair(_peaks(rad[sd == 0], width=prm.radius_peak_width_mm), _peaks(rad[sd == 1], width=prm.radius_peak_width_mm), prm)
    if bp is None:
        return None
    ra, rb, fa, fb = bp
    inl = ((np.abs(rad - ra) < prm.radius_peak_width_mm) & (sd == 0)) | ((np.abs(rad - rb) < prm.radius_peak_width_mm) & (sd == 1))
    if inl.sum() < 20:
        return None
    t = (P[s] @ ax)[inl]
    ang = np.arctan2(q[inl, 1] - cc[1], q[inl, 0] - cc[0])
    cover = len(np.unique(np.floor((ang + np.pi) / (2 * np.pi) * 12))) / 12
    on_axis = cc[0] * u + cc[1] * vv                      # a point of the axis line, in the plane through the origin normal to it
    centroid = P.mean(axis=0)
    centre = on_axis + ax * float((centroid - on_axis) @ ax)
    return {"axis": ax, "centre": centre, "r_a": ra, "r_b": rb, "fa": fa, "fb": fb, "overlap": float(t.max() - t.min()), "cover": float(cover),
            "inlier_fraction": float(inl.sum() / len(P)), "planarity": _planarity(N[s][inl])}


def _fit_spherical(P: np.ndarray, N: np.ndarray, side: np.ndarray, prm: JointParams) -> dict[str, Any] | None:
    c, _r = _trimmed_sphere(P)
    rad = np.linalg.norm(P - c, axis=1)
    radial = np.einsum("ij,ij->i", N, (P - c) / np.maximum(rad[:, None], 1e-9))
    al = np.abs(radial) > 0.93
    if al.sum() < 30:
        return None
    sd = side[al]
    bp = _best_pair(_peaks(rad[al][sd == 0], width=prm.radius_peak_width_mm), _peaks(rad[al][sd == 1], width=prm.radius_peak_width_mm), prm)
    if bp is None:
        return None
    ra, rb, fa, fb = bp
    inl = ((np.abs(rad[al] - ra) < prm.radius_peak_width_mm) & (sd == 0)) | ((np.abs(rad[al] - rb) < prm.radius_peak_width_mm) & (sd == 1))
    if inl.sum() < 20:
        return None
    return {"centre": c, "r_a": ra, "r_b": rb, "fa": fa, "fb": fb, "inlier_fraction": float(inl.sum() / len(P)), "planarity": _planarity(N[al][inl])}


def _revolute_confidence(f: dict[str, Any]) -> float:
    c = min(1.0, f["inlier_fraction"] * 2.0) * min(1.0, f["cover"] / 0.6) * min(1.0, f["overlap"] / 2.0)
    return float(c * (1.0 if f["planarity"] < 0.1 else 0.4))


def _spherical_confidence(f: dict[str, Any]) -> float:
    return float(min(1.0, f["inlier_fraction"] * 2.0) * min(1.0, f["planarity"] / 0.3))


HINGE_REACH_MM = 1.5          # wider than contact_radius: a print-in-place bore can clear its pin by nearly 1 mm


def pin_and_bore(Pa: np.ndarray, Na: np.ndarray, Pb: np.ndarray, Nb: np.ndarray, tree_a: cKDTree, tree_b: cKDTree, *, guided: bool = False) -> dict[str, Any] | None:
    """A hinge seen directly (D70): along one axis, one part has a round pin (normals outward) and the other a round bore (normals inward)
    about the same line, the bore slightly wider. Tried about x, y and z, the directions parts are modelled and printed in."""
    ma = np.isfinite(tree_b.query(Pa, distance_upper_bound=HINGE_REACH_MM)[0])
    mb = np.isfinite(tree_a.query(Pb, distance_upper_bound=HINGE_REACH_MM)[0])
    if ma.sum() < 150 or mb.sum() < 150:
        return None

    def circles(P: np.ndarray, N: np.ndarray, k: int) -> dict[int, tuple]:
        flat = np.abs(N[:, k]) < 0.25
        cols = [i for i in range(3) if i != k]
        q, n = P[flat][:, cols], N[flat][:, cols]
        n = n / np.maximum(np.linalg.norm(n, axis=1)[:, None], 1e-9)
        best: dict[int, tuple] = {}
        for r in np.arange(0.6, 5.01, 0.2):
            for sign in (1, -1):
                cells, count = np.unique(np.round((q - sign * r * n) / 0.3).astype(np.int64), axis=0, return_counts=True)
                if not len(count):
                    continue
                c = cells[count.argmax()] * 0.3
                d = q - c
                inl = np.abs(np.linalg.norm(d, axis=1) - r) < 0.2
                if inl.sum() < 150:
                    continue
                cover = len(set((np.arctan2(d[inl, 1], d[inl, 0]) // (np.pi / 6)).astype(int))) / 12
                score = count.max() * cover
                if sign not in best or score > best[sign][0]:
                    best[sign] = (score, float(r), c, cover, P[flat][inl][:, k])
        return best

    def guided_bore(P: np.ndarray, N: np.ndarray, k: int, pin: tuple) -> tuple | None:
        """A bore around a pin that was found first (D72): the bore wall is often only partly near the pin, which throws off a free circle fit. Take the
        points of the other part whose normals face the pin's axis from just outside it, and read the bore radius from them."""
        flat = np.abs(N[:, k]) < 0.25
        cols = [i for i in range(3) if i != k]
        q, n = P[flat][:, cols], N[flat][:, cols]
        n = n / np.maximum(np.linalg.norm(n, axis=1)[:, None], 1e-9)
        d = q - pin[2]
        dist = np.linalg.norm(d, axis=1)
        radial = d / np.maximum(dist[:, None], 1e-9)
        ok = (dist > pin[1] + 0.05) & (dist < pin[1] + 1.3) & (np.einsum("ij,ij->i", n, radial) < -0.85)
        if ok.sum() < 150:
            return None
        cover = len(set((np.arctan2(d[ok, 1], d[ok, 0]) // (np.pi / 6)).astype(int))) / 12
        if cover < 0.3:
            return None
        return (float(ok.sum()) * cover, float(np.median(dist[ok])), pin[2], cover, P[flat][ok][:, k])

    found = None
    for k in range(3):
        A, B = circles(Pa[ma], Na[ma], k), circles(Pb[mb], Nb[mb], k)
        for pin, bore, a_is_pin in ((A.get(1), B.get(-1), True), (B.get(1), A.get(-1), False)):
            if pin is None:
                continue
            if guided and (bore is None or abs(bore[1] - pin[1]) < 0.1 or float(np.linalg.norm(pin[2] - bore[2])) > 0.6):
                bore = guided_bore(Pb[mb], Nb[mb], k, pin) if a_is_pin else guided_bore(Pa[ma], Na[ma], k, pin) or bore     # D72
            if bore is None:
                continue
            clear, apart = bore[1] - pin[1], float(np.linalg.norm(pin[2] - bore[2]))
            overlap = float(min(pin[4].max(), bore[4].max()) - max(pin[4].min(), bore[4].min()))
            if not (0.1 <= clear <= 1.2 and apart <= 0.6 and overlap >= 2.0 and pin[3] >= 0.65 and bore[3] >= (0.3 if guided else 0.65)):
                continue
            conf = float((pin[3] + bore[3]) / 2 * (1 - apart / 1.2))
            if found is None or conf > found["confidence"]:
                centre = np.zeros(3)
                centre[[i for i in range(3) if i != k]] = (pin[2] + bore[2]) / 2
                centre[k] = float(np.median(bore[4]))
                found = {"kind": "revolute", "confidence": conf, "axis": np.eye(3)[k], "centre": centre, "overlap": overlap,
                         "cover": float(min(pin[3], bore[3])), "r_a": pin[1] if a_is_pin else bore[1], "r_b": bore[1] if a_is_pin else pin[1]}
    return found


def _inside_fraction(points: np.ndarray, tris: np.ndarray) -> float:
    """Share of `points` inside the closed mesh `tris`, by counting crossings of a ray going up."""
    a, b, c = tris[:, 0], tris[:, 1], tris[:, 2]
    d = (b[:, 1] - c[:, 1]) * (a[:, 0] - c[:, 0]) + (c[:, 0] - b[:, 0]) * (a[:, 1] - c[:, 1])
    ok = np.abs(d) > 1e-12
    a, b, c, d = a[ok], b[ok], c[ok], d[ok]
    n = 0
    for p in points:
        l1 = ((b[:, 1] - c[:, 1]) * (p[0] - c[:, 0]) + (c[:, 0] - b[:, 0]) * (p[1] - c[:, 1])) / d
        l2 = ((c[:, 1] - a[:, 1]) * (p[0] - c[:, 0]) + (a[:, 0] - c[:, 0]) * (p[1] - c[:, 1])) / d
        l3 = 1 - l1 - l2
        hit = (l1 >= 0) & (l2 >= 0) & (l3 >= 0) & (l1 * a[:, 2] + l2 * b[:, 2] + l3 * c[:, 2] > p[2])
        n += int(np.count_nonzero(hit)) % 2
    return n / max(len(points), 1)


def overlapping_shells(parts: dict[int, np.ndarray]) -> dict[int, int]:
    """Small parts that sit partly INSIDE a much bigger one (inlays such as paw pads). A printed joint has clearance, never overlap."""
    size = {k: float((v.reshape(-1, 3).max(0) - v.reshape(-1, 3).min(0)).max()) for k, v in parts.items() if len(v)}
    box = {k: (v.reshape(-1, 3).min(0), v.reshape(-1, 3).max(0)) for k, v in parts.items() if len(v)}
    rng = np.random.default_rng(0)
    out: dict[int, int] = {}                                     # small part -> the part it prints as one with
    for k in size:
        pts = parts[k].reshape(-1, 3)
        pts = pts[rng.choice(len(pts), size=min(200, len(pts)), replace=False)]
        for h in size:
            if size[k] < 0.35 * size[h] and np.all(box[k][0] <= box[h][1]) and np.all(box[h][0] <= box[k][1]) and _inside_fraction(pts, parts[h]) > 0.2:
                out[k] = h
                break
    return out


def cluster_key(object_id: int, a: int, b: int, kind: str, centre: np.ndarray) -> str:
    """Stable-ish id for a candidate (centre rounded to 0.5 mm). The service matches saved decisions by position as well, since rounding can flip."""
    r = np.round(np.asarray(centre) * 2) / 2
    h = hashlib.sha1(f"{object_id}|{min(a, b)}|{max(a, b)}|{kind}|{r[0]:.1f},{r[1]:.1f},{r[2]:.1f}".encode()).hexdigest()
    return h[:12]


def _plain(v: Any) -> Any:
    if isinstance(v, np.ndarray):
        return np.round(v.astype(float), 4).tolist()
    if isinstance(v, (np.floating, float)):
        return round(float(v), 4)
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    return v


def detect_joints(parts: dict[int, np.ndarray], names: dict[int, str] | None = None, *, object_id: int = 0,
                  params: JointParams | None = None, scale: float = 1.0) -> dict[str, Any]:
    """`detect_joints_core` for an object that is printed at `scale` times the file's size (D54): every distance threshold is in printed
    millimetres, so the mesh is scaled up, the detector run, and the lengths in the result scaled back to the file's own units
    (centres and the overlay stay valid in the file's space, where the viewer and the movement preview use them)."""
    if abs(scale - 1.0) < 0.01:
        return detect_joints_core(parts, names, object_id=object_id, params=params)
    res = detect_joints_core({k: v * scale for k, v in parts.items()}, names, object_id=object_id, params=params)
    inv = 1.0 / scale
    for j in res["joints"]:
        j["centre"] = [c * inv for c in j["centre"]]
        for k in ("radius_a_mm", "radius_b_mm", "clearance_mm", "overlap_mm"):
            if j.get(k) is not None:
                j[k] = j[k] * inv
        j["overlay"] = [[c * inv for c in pt] for pt in j["overlay"]]
        ev = j["evidence"]
        ev["extent_mm"] = [x * inv for x in ev["extent_mm"]]
        ev["min_gap_mm"] = ev["min_gap_mm"] * inv
        j["key"] = cluster_key(object_id, j["part_a"], j["part_b"], j["kind"], np.asarray(j["centre"]))
    res["warnings"].append(f"this object is printed at {scale:.3g} times the file's size; lengths below are in the file's own units, the detector ran at printed size")
    return res


def detect_joints_core(parts: dict[int, np.ndarray], names: dict[int, str] | None = None, *, object_id: int = 0,
                       params: JointParams | None = None) -> dict[str, Any]:
    """`parts` = {part_id: (n,3,3) triangles in one common space, mm}. Returns
    {joints: [{key, kind, part_a, part_b, ..., confidence, alternatives, evidence}], parts_without_joints, params, warnings}."""
    prm = params or JointParams()
    names = names or {}
    rng = np.random.default_rng(prm.seed)
    ids = sorted(parts)
    warnings: list[str] = []
    boxes = {k: (parts[k].reshape(-1, 3).min(axis=0), parts[k].reshape(-1, 3).max(axis=0)) for k in ids if len(parts[k])}
    samples: dict[int, tuple[np.ndarray, np.ndarray]] = {}
    trees: dict[int, cKDTree] = {}

    def sampled(k: int) -> tuple[np.ndarray, np.ndarray]:
        if k not in samples:
            samples[k] = sample_surface(parts[k], prm.spacing_mm, rng, prm.max_points_per_part)
            trees[k] = cKDTree(samples[k][0])
        return samples[k]

    absorbed = overlapping_shells(parts)
    if absorbed:
        ids = [k for k in ids if k not in absorbed]
        warnings.append(f"{len(absorbed)} small shell(s) overlap a bigger part, so they print as one piece with it and are not looked at as joints")

    out: list[dict[str, Any]] = []
    touched: set[int] = set()
    for a, b in itertools.combinations([k for k in ids if k in boxes], 2):
        (alo, ahi), (blo, bhi) = boxes[a], boxes[b]
        pad = prm.contact_radius_mm
        if np.any(alo - pad > bhi) or np.any(blo - pad > ahi):
            continue
        Pa, Na = sampled(a)
        Pb, Nb = sampled(b)
        da, _ = trees[b].query(Pa, distance_upper_bound=prm.contact_radius_mm)
        db, _ = trees[a].query(Pb, distance_upper_bound=prm.contact_radius_mm)
        ma, mb = np.isfinite(da), np.isfinite(db)
        if ma.sum() < prm.min_pair_points:
            continue
        P = np.vstack([Pa[ma], Pb[mb]])
        N = np.vstack([Na[ma], Nb[mb]])
        side = np.r_[np.zeros(int(ma.sum())), np.ones(int(mb.sum()))]
        pairs = cKDTree(P).query_pairs(prm.cluster_link_mm, output_type="ndarray")
        if not len(pairs):
            continue
        g = coo_matrix((np.ones(len(pairs)), (pairs[:, 0], pairs[:, 1])), shape=(len(P), len(P)))
        _nc, lab = connected_components(g, directed=False)
        sizes = np.bincount(lab)
        gap = float(min(da[ma].min() if ma.any() else np.inf, db[mb].min() if mb.any() else np.inf))
        for ci in np.argsort(-sizes)[:4]:
            if sizes[ci] < prm.min_cluster_points:
                continue
            m = lab == ci
            Pc, Nc, Sc = P[m], N[m], side[m]
            found: list[dict[str, Any]] = []
            rv = _fit_revolute(Pc, Nc, Sc, prm)
            if rv is not None:
                rv["kind"], rv["confidence"] = "revolute", _revolute_confidence(rv)
                found.append(rv)
            sp = _fit_spherical(Pc, Nc, Sc, prm)
            if sp is not None:
                sp["kind"], sp["confidence"] = "spherical", _spherical_confidence(sp)
                found.append(sp)
            found.sort(key=lambda f: -f["confidence"])
            ext = Pc.max(0) - Pc.min(0)
            take = rng.choice(len(Pc), size=min(prm.overlay_points, len(Pc)), replace=False)
            if found and found[0]["confidence"] >= prm.min_confidence:
                best = found[0]
                alts = [{"kind": f["kind"], "confidence": f["confidence"]} for f in found[1:] if f["confidence"] >= 0.15]
            else:
                best = {"kind": "contact", "confidence": 0.0, "centre": Pc.mean(axis=0), "r_a": None, "r_b": None}
                alts = [{"kind": f["kind"], "confidence": f["confidence"]} for f in found if f["confidence"] >= 0.1]
            ra, rb = best.get("r_a"), best.get("r_b")
            j: dict[str, Any] = {
                "kind": best["kind"], "part_a": a, "part_b": b, "part_a_name": names.get(a), "part_b_name": names.get(b),
                "centre": best["centre"], "axis": _canonical_axis(best["axis"]) if "axis" in best else None,
                "radius_a_mm": ra, "radius_b_mm": rb,
                "clearance_mm": abs(ra - rb) if ra is not None and rb is not None else None,
                "overlap_mm": best.get("overlap"), "coverage": best.get("cover"),
                "confidence": best["confidence"], "alternatives": alts,
                "evidence": {"contact_points": int(sizes[ci]), "extent_mm": [float(x) for x in ext], "min_gap_mm": gap,
                             "inlier_fraction": best.get("inlier_fraction"), "planarity": best.get("planarity")},
                "overlay": Pc[take],
            }
            j["key"] = cluster_key(object_id, a, b, j["kind"], j["centre"])
            out.append(j)
            touched.update((a, b))
    verified: set[tuple[int, int]] = set()
    for a, b in itertools.combinations([k for k in ids if k in boxes], 2):
        if np.any(boxes[a][0] - HINGE_REACH_MM > boxes[b][1]) or np.any(boxes[b][0] - HINGE_REACH_MM > boxes[a][1]):
            continue
        (Pa, Na), (Pb, Nb) = sampled(a), sampled(b)
        h = pin_and_bore(Pa, Na, Pb, Nb, trees[a], trees[b])
        if h is None and any((j["part_a"], j["part_b"]) == (a, b) and (j["kind"] == "contact" or j["confidence"] < 0.6) for j in out):
            h = pin_and_bore(Pa, Na, Pb, Nb, trees[a], trees[b], guided=True)     # a pair that only touches: look again, bore found from its pin (D72)
        if h is None:
            continue
        verified.add((a, b))
        out = [j for j in out if (j["part_a"], j["part_b"]) != (a, b)]
        ring = Pa[np.linalg.norm(Pa - h["centre"], axis=1) < max(h["r_a"], h["r_b"]) + 0.5]
        ring = ring if len(ring) else Pa
        j = {"kind": "revolute", "part_a": a, "part_b": b, "part_a_name": names.get(a), "part_b_name": names.get(b), "centre": h["centre"],
             "axis": h["axis"], "radius_a_mm": h["r_a"], "radius_b_mm": h["r_b"], "clearance_mm": abs(h["r_a"] - h["r_b"]),
             "overlap_mm": h["overlap"], "coverage": h["cover"], "confidence": h["confidence"], "alternatives": [],
             "evidence": {"contact_points": int(len(ring)), "extent_mm": [float(x) for x in np.ptp(ring, axis=0)],
                          "min_gap_mm": float(trees[b].query(ring)[0].min()), "inlier_fraction": None, "planarity": None},
             "overlay": ring[rng.choice(len(ring), size=min(prm.overlay_points, len(ring)), replace=False)]}
        j["key"] = cluster_key(object_id, a, b, "revolute", h["centre"])
        out.append(j)
        touched.update((a, b))
    if verified:                                             # with real pins found, a weak curve-fit elsewhere is only a place that touches
        for j in out:
            if j["kind"] == "revolute" and (j["part_a"], j["part_b"]) not in verified and j["confidence"] < 0.6:
                j.update(kind="contact", confidence=0.0, axis=None)
    for j in out:                                            # so the movement preview can take inlays along
        j["evidence"]["carries"] = {str(k): h for k, h in absorbed.items()}
    out.sort(key=lambda j: -j["confidence"])
    seen: set[tuple[int, int]] = set()                       # two parts are joined once: keep the strongest reading of each pair (D70)
    out = [j for j in out if (j["part_a"], j["part_b"]) not in seen and not seen.add((j["part_a"], j["part_b"]))]
    if not out:
        warnings.append("no touching or nearly touching parts were found; parts that never come within "
                        f"{prm.contact_radius_mm} mm of each other cannot be joined by this detector")
    return {"joints": _plain(out), "parts_without_joints": [k for k in ids if k not in touched], "absorbed": sorted(absorbed), "params": asdict(prm), "warnings": warnings}
