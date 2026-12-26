"""Software thumbnail renderer for meshes (STL, OBJ, 3MF). No GPU, no OpenGL, no extra dependencies beyond numpy.

Method: sample points on the triangles (area-weighted), project them orthographically from a fixed 3/4 view (Z up, the 3D
printing convention), keep the nearest point per pixel (z-buffer), shade with the triangle normal, then close tiny gaps.
It is a *picture for a vision model and a human reviewer*, not a measurement: build-item transforms in 3MF files are not
applied, units are irrelevant (the view is fitted to the model), and very large meshes are sub-sampled by stride.
"""
from __future__ import annotations

import io
import struct
import zlib
import zipfile
import xml.parsers.expat
from dataclasses import dataclass
from typing import BinaryIO

import numpy as np

from app.services.asset_indexer.metadata import _STL_DTYPE, _stl_ascii_chunks

RENDERER_VERSION = 1
RENDERABLE = ("stl", "obj", "3mf")


class RenderError(Exception):
    """The file cannot be rendered (reason is shown to the user)."""


@dataclass
class Loaded:
    triangles: np.ndarray  # (n, 3, 3) float32, already sub-sampled
    total: int


def _subsample(chunks: list[np.ndarray], total: int, max_tris: int) -> Loaded:
    arr = np.concatenate(chunks) if chunks else np.zeros((0, 3, 3), np.float32)
    if len(arr) > max_tris:
        arr = arr[np.linspace(0, len(arr) - 1, max_tris).astype(np.int64)]
    return Loaded(arr.astype(np.float32, copy=False), total)


def load_stl(stream: BinaryIO, size: int, max_tris: int) -> Loaded:
    head = stream.read(84)
    if len(head) == 84:
        n = struct.unpack("<I", head[80:84])[0]
        if 84 + 50 * n == size:
            stride = max(1, n // max_tris)
            data = np.frombuffer(stream.read(n * 50), dtype=_STL_DTYPE)["v"]
            return Loaded(np.ascontiguousarray(data[::stride]).astype(np.float32), n)
    stream.seek(0)
    chunks, total = [], 0
    for c in _stl_ascii_chunks(stream):
        chunks.append(c)
        total += len(c)
    if total == 0:
        raise RenderError("not a valid STL")
    return _subsample(chunks, total, max_tris)


def load_obj(stream: BinaryIO, size: int, max_tris: int) -> Loaded:
    verts: list[tuple[float, float, float]] = []
    tris: list[tuple[int, int, int]] = []
    text = io.TextIOWrapper(stream, encoding="utf-8", errors="replace", newline=None)
    try:
        for line in text:
            if line.startswith("v "):
                p = line.split()
                verts.append((float(p[1]), float(p[2]), float(p[3])))
            elif line.startswith("f "):
                idx = []
                for tok in line.split()[1:]:
                    i = int(tok.split("/")[0])
                    idx.append(i - 1 if i > 0 else len(verts) + i)
                for k in range(1, len(idx) - 1):          # fan triangulation
                    tris.append((idx[0], idx[k], idx[k + 1]))
    except (ValueError, IndexError) as exc:
        raise RenderError(f"malformed OBJ: {exc}") from exc
    finally:
        text.detach()
    if not tris or not verts:
        raise RenderError("OBJ has no faces")
    v = np.array(verts, dtype=np.float32)
    t = np.array(tris, dtype=np.int64)
    if t.min() < 0 or t.max() >= len(v):
        raise RenderError("OBJ face refers to a missing vertex")
    return _subsample([v[t]], len(t), max_tris)


def load_3mf(stream: BinaryIO, size: int, max_tris: int, max_xml_bytes: int = 512 * 1024 * 1024) -> Loaded:
    try:
        zf = zipfile.ZipFile(stream)
    except zipfile.BadZipFile as exc:
        raise RenderError("not a valid 3MF package") from exc
    with zf:
        lower = {n.lower(): n for n in zf.namelist()}
        name = lower.get("3d/3dmodel.model") or next((n for n in zf.namelist() if n.lower().endswith(".model")), None)
        if name is None:
            raise RenderError("no 3D model part in package")
        if zf.getinfo(name).file_size > max_xml_bytes:
            raise RenderError("model XML larger than the configured limit")
        verts: list[float] = []
        tris: list[int] = []
        offsets: list[int] = []
        state = {"base": 0}

        def start(tag: str, attrs: dict[str, str]) -> None:
            t = tag.rsplit("}", 1)[-1]
            if t == "mesh":
                state["base"] = len(verts) // 3
            elif t == "vertex":
                verts.extend((float(attrs["x"]), float(attrs["y"]), float(attrs["z"])))
            elif t == "triangle":
                b = state["base"]
                tris.extend((b + int(attrs["v1"]), b + int(attrs["v2"]), b + int(attrs["v3"])))

        parser = xml.parsers.expat.ParserCreate(namespace_separator="}")
        parser.StartElementHandler = start
        try:
            with zf.open(name) as f:
                while True:
                    data = f.read(1 << 20)
                    parser.Parse(data, not data)
                    if not data:
                        break
        except (xml.parsers.expat.ExpatError, KeyError, ValueError) as exc:
            raise RenderError(f"malformed 3MF model XML: {exc}") from exc
    if not tris:
        raise RenderError("3MF has no triangles")
    v = np.array(verts, dtype=np.float32).reshape(-1, 3)
    t = np.array(tris, dtype=np.int64).reshape(-1, 3)
    if t.max() >= len(v) or t.min() < 0:
        raise RenderError("3MF triangle refers to a missing vertex")
    return _subsample([v[t]], len(t), max_tris)


def load_mesh(stream: BinaryIO, extension: str, size: int, max_tris: int) -> Loaded:
    ext = extension.lower().lstrip(".")
    if ext == "stl":
        return load_stl(stream, size, max_tris)
    if ext == "obj":
        return load_obj(stream, size, max_tris)
    if ext == "3mf":
        return load_3mf(stream, size, max_tris)
    raise RenderError(f"{ext or 'this'} files cannot be rendered (supported: STL, OBJ, 3MF)")


# ------------------------------------------------------------------------------------------------ rendering

def render_rgb(tris: np.ndarray, size: int = 384, azimuth_deg: float = 35.0, elevation_deg: float = 28.0,
               samples: int = 2_000_000, seed: int = 1) -> np.ndarray:
    """(size, size, 3) uint8 image, white background. Deterministic for a given mesh (fixed seed)."""
    t = tris.astype(np.float64)
    ok = np.isfinite(t).all(axis=(1, 2))
    t = t[ok]
    if len(t) == 0:
        raise RenderError("mesh has no valid triangles")
    e1, e2 = t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]
    cross = np.cross(e1, e2)
    area = np.linalg.norm(cross, axis=1) / 2
    keep = area > 1e-12
    if not keep.any():
        raise RenderError("mesh has no non-degenerate triangles")
    t, cross, area = t[keep], cross[keep], area[keep]
    normals = cross / (2 * area)[:, None]

    rng = np.random.default_rng(seed)
    n_s = int(min(samples, size * size * 12))   # density is set by the image area, not by the triangle count
    idx = rng.choice(len(t), size=n_s, p=area / area.sum())
    r1, r2 = np.sqrt(rng.random(n_s)), rng.random(n_s)
    w0, w1, w2 = 1 - r1, r1 * (1 - r2), r1 * r2
    pts = w0[:, None] * t[idx, 0] + w1[:, None] * t[idx, 1] + w2[:, None] * t[idx, 2]
    nrm = normals[idx]

    az, el = np.radians(azimuth_deg), np.radians(elevation_deg)
    rz = np.array([[np.cos(az), -np.sin(az), 0], [np.sin(az), np.cos(az), 0], [0, 0, 1]])
    rx = np.array([[1, 0, 0], [0, np.cos(el), -np.sin(el)], [0, np.sin(el), np.cos(el)]])
    rot = rx @ rz.T                      # world -> camera: after this, +x right, +z up (screen), +y depth (away)
    p = pts @ rot.T
    nc = nrm @ rot.T
    # Screen: x -> horizontal, z -> vertical (up); depth = y (smaller = nearer)
    sx, sy, depth = p[:, 0], p[:, 2], p[:, 1]
    lo = np.array([sx.min(), sy.min()])
    hi = np.array([sx.max(), sy.max()])
    span = float((hi - lo).max()) or 1.0
    margin = 0.08
    scale = (size * (1 - 2 * margin)) / span
    cx = ((sx - (lo[0] + hi[0]) / 2) * scale + size / 2).astype(np.int64)
    cy = (size / 2 - (sy - (lo[1] + hi[1]) / 2) * scale).astype(np.int64)
    inside = (cx >= 0) & (cx < size) & (cy >= 0) & (cy < size)
    cx, cy, depth, nc = cx[inside], cy[inside], depth[inside], nc[inside]

    order = np.argsort(-depth)           # far first, so the nearest write wins
    flat = cy[order] * size + cx[order]
    shade_src = nc[order]
    # two-sided lighting: light from upper-left-front in camera space
    light = np.array([-0.45, -0.6, 0.66])
    light /= np.linalg.norm(light)
    lam = np.abs(shade_src @ light)
    lum = 0.30 + 0.70 * lam
    buf = np.full(size * size, np.nan)
    buf[flat] = lum
    img = buf.reshape(size, size)

    # close pinholes: uncovered pixels with >= 5 covered neighbours take the neighbour mean
    cov = ~np.isnan(img)
    pad = np.pad(np.where(cov, img, 0.0), 1)
    padc = np.pad(cov.astype(np.float64), 1)
    sums = sum(pad[dy:dy + size, dx:dx + size] for dy in range(3) for dx in range(3))
    cnt = sum(padc[dy:dy + size, dx:dx + size] for dy in range(3) for dx in range(3))
    fill = (~cov) & (cnt >= 5)
    img = np.where(fill, sums / np.maximum(cnt, 1), img)

    rgb = np.empty((size, size, 3), np.float64)
    base = np.array([0.36, 0.52, 0.74])  # a neutral blue-grey "clay" colour
    covered = ~np.isnan(img)
    for c in range(3):
        rgb[..., c] = np.where(covered, base[c] * np.nan_to_num(img) * 1.25 + 0.05, 1.0)
    return np.clip(rgb * 255, 0, 255).astype(np.uint8)


def png_bytes(rgb: np.ndarray) -> bytes:
    h, w, _ = rgb.shape
    raw = b"".join(b"\x00" + rgb[y].tobytes() for y in range(h))

    def chunk(tag: bytes, data: bytes) -> bytes:
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def render_png(stream: BinaryIO, extension: str, size_bytes: int, px: int, max_tris: int) -> tuple[bytes, int, int]:
    """(png, triangles_total, triangles_used)."""
    loaded = load_mesh(stream, extension, size_bytes, max_tris)
    return png_bytes(render_rgb(loaded.triangles, px)), loaded.total, len(loaded.triangles)
