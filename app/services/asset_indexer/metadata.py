"""Format-specific metadata extraction.

Rules (spec 6.4):
- STL/OBJ units are always "unknown": neither format carries reliable unit information.
- 3MF units come from the model's explicit `unit` attribute (default millimeter per the 3MF spec).
- G-code comment values are reported as *unverified hints*, never as verified statistics.
- Anything that cannot be inspected returns {"inspected": False, "reason": ...}; nothing is guessed.
"""
from __future__ import annotations

import io
import re
import struct
import xml.parsers.expat
import zipfile
from dataclasses import dataclass
from typing import Any, BinaryIO, Callable, Iterable, Iterator

import numpy as np

from app.services.asset_indexer.formats import FormatRegistry


@dataclass(frozen=True)
class MetadataLimits:
    max_topology_triangles: int = 2_000_000
    max_components_triangles: int = 300_000
    max_xml_bytes: int = 512 * 1024 * 1024


def _r(x: float, nd: int = 6) -> float:
    return round(float(x), nd)


# --------------------------------------------------------------------------- mesh statistics

_STL_DTYPE = np.dtype([("normal", "<f4", (3,)), ("v", "<f4", (3, 3)), ("attr", "<u2")])
assert _STL_DTYPE.itemsize == 50


def _mesh_stats(chunks: Iterable[np.ndarray], limits: MetadataLimits) -> dict[str, Any]:
    """chunks yields float arrays of shape (n, 3, 3) (n triangles x 3 vertices x xyz)."""
    tri_count = invalid = degenerate = 0
    mn = np.full(3, np.inf)
    mx = np.full(3, -np.inf)
    signed_volume = area = 0.0
    stored: list[np.ndarray] | None = []

    for arr in chunks:
        n = len(arr)
        if n == 0:
            continue
        tri_count += n
        finite = np.isfinite(arr).all(axis=(1, 2))
        bad = n - int(finite.sum())
        if bad:
            invalid += bad
            arr = arr[finite]
            if len(arr) == 0:
                continue
        a = arr.astype(np.float64)
        pts = a.reshape(-1, 3)
        mn = np.minimum(mn, pts.min(axis=0))
        mx = np.maximum(mx, pts.max(axis=0))
        v0, v1, v2 = a[:, 0], a[:, 1], a[:, 2]
        tri_area = 0.5 * np.linalg.norm(np.cross(v1 - v0, v2 - v0), axis=1)
        area += float(tri_area.sum())
        degenerate += int((tri_area == 0).sum())
        signed_volume += float(np.einsum("ij,ij->i", v0, np.cross(v1, v2)).sum() / 6.0)
        if stored is not None:
            if tri_count > limits.max_topology_triangles:
                stored = None
            else:
                stored.append(arr)

    notes: list[str] = []
    result: dict[str, Any] = {
        "triangle_count": tri_count,
        "invalid_triangles": invalid,
        "degenerate_triangles": degenerate,
        "geometry_valid": tri_count > 0 and invalid == 0,
        "units": "unknown",
        "units_source": None,
    }
    if tri_count == 0 or not np.isfinite(mn).all():
        result.update(bounding_box=None, surface_area=None, volume=None, watertight=None,
                      vertex_count=None, separate_objects=None)
        notes.append("no valid triangles")
        result["notes"] = notes
        return result

    result["bounding_box"] = {
        "min": [_r(x) for x in mn],
        "max": [_r(x) for x in mx],
        "size": [_r(x) for x in (mx - mn)],
    }
    result["surface_area"] = _r(area)
    result["signed_volume_raw"] = _r(signed_volume)

    topology_ok = stored is not None and invalid == 0
    if not topology_ok:
        reason = "invalid triangles present" if invalid else f"more than {limits.max_topology_triangles} triangles"
        notes.append(f"topology checks skipped: {reason}")
        result.update(vertex_count=None, watertight=None, open_edges=None, non_manifold_edges=None,
                      separate_objects=None, volume=None)
        result["notes"] = notes
        return result

    tris = np.concatenate(stored)  # type: ignore[arg-type]
    verts = tris.reshape(-1, 3)
    uniq, inv = np.unique(verts, axis=0, return_inverse=True)
    idx = np.asarray(inv).reshape(-1, 3).astype(np.int64)
    n_vert = len(uniq)
    result["vertex_count"] = n_vert

    a_ = np.concatenate([idx[:, 0], idx[:, 1], idx[:, 2]])
    b_ = np.concatenate([idx[:, 1], idx[:, 2], idx[:, 0]])
    undirected = np.minimum(a_, b_) * n_vert + np.maximum(a_, b_)
    _, counts = np.unique(undirected, return_counts=True)
    open_edges = int((counts == 1).sum())
    non_manifold = int((counts > 2).sum())
    directed = a_ * n_vert + b_
    consistent = len(np.unique(directed)) == len(directed)
    has_zero_edges = bool((a_ == b_).any())
    watertight = open_edges == 0 and non_manifold == 0 and consistent and not has_zero_edges
    result.update(watertight=watertight, open_edges=open_edges, non_manifold_edges=non_manifold)
    # Volume is only meaningful for a closed, consistently oriented mesh.
    result["volume"] = _r(abs(signed_volume)) if watertight else None
    if not watertight:
        notes.append("mesh is not watertight: volume reported as null")

    if tri_count <= limits.max_components_triangles:
        parent = list(range(n_vert))

        def find(x: int) -> int:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        for i0, i1, i2 in idx.tolist():
            for p, q in ((i0, i1), (i1, i2)):
                rp, rq = find(p), find(q)
                if rp != rq:
                    parent[rp] = rq
        result["separate_objects"] = len({find(i) for i in set(idx.ravel().tolist())})
    else:
        result["separate_objects"] = None
        notes.append(f"connected components skipped: more than {limits.max_components_triangles} triangles")
    result["notes"] = notes
    return result


# --------------------------------------------------------------------------- STL

def _stl_binary_chunks(stream: BinaryIO, n: int, chunk: int = 100_000) -> Iterator[np.ndarray]:
    remaining = n
    while remaining > 0:
        k = min(chunk, remaining)
        buf = stream.read(k * 50)
        if len(buf) != k * 50:
            raise ValueError("truncated binary STL")
        yield np.frombuffer(buf, dtype=_STL_DTYPE)["v"]
        remaining -= k


def _stl_ascii_chunks(stream: BinaryIO, chunk: int = 50_000) -> Iterator[np.ndarray]:
    text = io.TextIOWrapper(stream, encoding="utf-8", errors="replace", newline=None)
    verts: list[tuple[float, float, float]] = []
    tris: list[list[tuple[float, float, float]]] = []
    try:
        for line in text:
            s = line.strip()
            if s.startswith("vertex"):
                parts = s.split()
                if len(parts) != 4:
                    raise ValueError(f"malformed ASCII STL vertex line: {s[:60]!r}")
                verts.append((float(parts[1]), float(parts[2]), float(parts[3])))
                if len(verts) == 3:
                    tris.append(verts)
                    verts = []
                    if len(tris) >= chunk:
                        yield np.array(tris, dtype=np.float32)
                        tris = []
        if verts:
            raise ValueError("incomplete facet in ASCII STL")
        if tris:
            yield np.array(tris, dtype=np.float32)
    finally:
        text.detach()


def parse_stl(stream: BinaryIO, size: int, limits: MetadataLimits) -> dict[str, Any]:
    head = stream.read(84)
    variant = "ascii"
    if len(head) == 84:
        n = struct.unpack("<I", head[80:84])[0]
        if 84 + 50 * n == size:
            variant = "binary"
            out = _mesh_stats(_stl_binary_chunks(stream, n), limits)
    if variant == "ascii":
        stream.seek(0)
        out = _mesh_stats(_stl_ascii_chunks(stream), limits)
        if out["triangle_count"] == 0:
            # Neither a size-consistent binary STL nor an ASCII STL with facets: report it, don't call it empty.
            raise ValueError("not a valid STL: size does not match the binary triangle count and no ASCII facets were found")
    out.update(inspected=True, parser="stl", format_variant=variant)
    out["notes"] = out.get("notes", []) + ["STL has no unit information; units are unknown"]
    return out


# --------------------------------------------------------------------------- OBJ

def parse_obj(stream: BinaryIO, size: int, limits: MetadataLimits) -> dict[str, Any]:
    text = io.TextIOWrapper(stream, encoding="utf-8", errors="replace", newline=None)
    mn = [float("inf")] * 3
    mx = [float("-inf")] * 3
    vertices = faces = triangles = groups = 0
    try:
        for line in text:
            if line.startswith("v "):
                parts = line.split()
                if len(parts) < 4:
                    continue
                try:
                    xyz = (float(parts[1]), float(parts[2]), float(parts[3]))
                except ValueError:
                    continue
                vertices += 1
                for i in range(3):
                    mn[i] = min(mn[i], xyz[i])
                    mx[i] = max(mx[i], xyz[i])
            elif line.startswith("f "):
                faces += 1
                triangles += max(len(line.split()) - 3, 0)
            elif line.startswith(("o ", "g ")):
                groups += 1
    finally:
        text.detach()
    bbox = None
    if vertices:
        bbox = {"min": [_r(x) for x in mn], "max": [_r(x) for x in mx],
                "size": [_r(b - a) for a, b in zip(mn, mx)]}
    return {
        "inspected": True, "parser": "obj", "units": "unknown", "units_source": None,
        "vertex_count": vertices, "face_count": faces, "triangle_count": triangles,
        "object_groups": groups, "bounding_box": bbox,
        "notes": ["OBJ has no unit information; units are unknown",
                  "volume, surface area and watertightness are not computed for OBJ in this version"],
    }


# --------------------------------------------------------------------------- 3MF

_SLICER_PROJECT_NAMES = (
    "Metadata/project_settings.config", "Metadata/slice_info.config",
    "Metadata/model_settings.config", "Metadata/Slic3r_PE.config", "Metadata/Slic3r_PE_model.config",
)
_HEADER_ITEM = re.compile(r'<header_item\s+key="([^"]+)"\s+value="([^"]*)"')


_ORIGIN_PREFIXES = (("orcaslicer", "orcaslicer"), ("orca slicer", "orcaslicer"), ("snapmaker", "orcaslicer"), ("orca-", "orcaslicer"), ("orca_", "orcaslicer"), ("bambustudio", "bambu_studio"), ("bambu studio", "bambu_studio"),
                    ("prusaslicer", "prusaslicer"), ("slic3r", "slic3r"), ("cura", "cura"), ("superslicer", "superslicer"), ("forge", "forge"),
                    ("fusion", "fusion360"), ("autodesk", "fusion360"), ("3d builder", "3dbuilder"), ("microsoft", "3dbuilder"), ("blender", "blender"),
                    ("tinkercad", "tinkercad"), ("onshape", "onshape"), ("solidworks", "solidworks"), ("meshmixer", "meshmixer"))
_VERSION = re.compile(r"[-\s_]v?(\d+(?:\.\d+){1,4})")


def classify_application(application: str | None) -> dict[str, Any]:
    """What a 3MF's <metadata name="Application"> text says made it: {"application": text, "origin_app": id or None, "origin_version": text or None}.
    Examples: "BambuStudio-02.03.00.62" -> bambu_studio 02.03.00.62, "OrcaSlicer-2.2.0" -> orcaslicer 2.2.0."""
    text = (application or "").strip()
    low = text.lower()
    app = next((a for prefix, a in _ORIGIN_PREFIXES if low.startswith(prefix) or prefix in low), None)
    m = _VERSION.search(text)
    return {"application": text or None, "origin_app": app, "origin_version": m.group(1) if m else None}


def _threemf_project_info(zf: zipfile.ZipFile, names: list[str]) -> dict[str, Any]:
    """How many filaments a slicer project uses, from its own settings files (never from the mesh): the project's filament slots and, per object, the
    distinct extruders its object and parts are assigned to. Colours painted onto triangles are NOT counted (only the slicer's slot list knows them)."""
    out: dict[str, Any] = {}
    try:
        if "Metadata/project_settings.config" in names and zf.getinfo("Metadata/project_settings.config").file_size < 8 * 1024 * 1024:
            import json as _json
            cfg = _json.loads(zf.read("Metadata/project_settings.config").decode("utf-8", errors="replace"))
            cols = cfg.get("filament_colour")
            if isinstance(cols, list):
                out["filament_slots"] = len(cols)
            for key in ("printer_settings_id", "printer_model"):
                if isinstance(cfg.get(key), str) and cfg[key]:
                    out[key] = cfg[key][:80]
    except (ValueError, OSError, KeyError, zipfile.BadZipFile):
        pass
    try:
        if "Metadata/model_settings.config" in names and zf.getinfo("Metadata/model_settings.config").file_size < 4 * 1024 * 1024:
            import xml.etree.ElementTree as _ET
            root = _ET.fromstring(zf.read("Metadata/model_settings.config"))
            per: dict[str, int] = {}
            for obj in root.iter("object"):
                ext: set[str] = set()
                for md in obj.iter("metadata"):
                    if md.get("key") == "extruder" and md.get("value"):
                        ext.add(md.get("value") or "")
                if obj.get("id"):
                    per[obj.get("id") or ""] = max(1, len(ext))
            if per:
                out["object_filaments"] = per
                out["max_filaments_in_object"] = max(per.values())
            out["plate_count"] = sum(1 for _ in root.iter("plate"))
    except Exception:                      # a settings file that does not parse is simply not used
        pass
    return out


def parse_3mf(stream: BinaryIO, size: int, limits: MetadataLimits) -> dict[str, Any]:
    with zipfile.ZipFile(stream) as zf:
        names = zf.namelist()
        lower = {n.lower(): n for n in names}
        model_name = lower.get("3d/3dmodel.model") or next((n for n in names if n.lower().endswith(".model")), None)
        out: dict[str, Any] = {
            "inspected": True, "parser": "threemf", "package_entries": len(names),
            "slicer_project_files": [n for n in names if n in _SLICER_PROJECT_NAMES],
            "has_embedded_gcode": any(n.lower().endswith(".gcode") for n in names),
            "notes": ["bounding box ignores build-item transforms and component placement"],
        }
        if model_name is None:
            out.update(inspected=False, reason="no 3D model part found in package")
            return out
        info = zf.getinfo(model_name)
        if info.file_size > limits.max_xml_bytes:
            out.update(inspected=False, reason="model XML larger than configured limit")
            return out

        state = {"unit": None, "objects": 0, "meshes": 0, "vertices": 0, "triangles": 0,
                 "items": 0, "components": 0}
        cur: dict[str, Any] = {"name": None, "buf": []}
        found: dict[str, str] = {}
        mn = [float("inf")] * 3
        mx = [float("-inf")] * 3

        def start(name: str, attrs: dict[str, str]) -> None:
            tag = name.rsplit("}", 1)[-1]
            if tag == "model":
                state["unit"] = attrs.get("unit")
            elif tag == "object":
                state["objects"] += 1
            elif tag == "mesh":
                state["meshes"] += 1
            elif tag == "vertex":
                state["vertices"] += 1
                try:
                    xyz = (float(attrs["x"]), float(attrs["y"]), float(attrs["z"]))
                except (KeyError, ValueError):
                    return
                for i in range(3):
                    mn[i] = min(mn[i], xyz[i])
                    mx[i] = max(mx[i], xyz[i])
            elif tag == "triangle":
                state["triangles"] += 1
            elif tag == "item":
                state["items"] += 1
            elif tag == "component":
                state["components"] += 1
            elif tag == "metadata" and attrs.get("name") in ("Application", "BambuStudio:3mfVersion", "Title", "Designer"):
                cur["name"], cur["buf"] = attrs.get("name"), []

        def chars(data: str) -> None:
            if cur["name"] and sum(len(x) for x in cur["buf"]) < 200:
                cur["buf"].append(data)

        def end(name: str) -> None:
            if name.rsplit("}", 1)[-1] == "metadata" and cur["name"]:
                found.setdefault(cur["name"], "".join(cur["buf"]).strip()[:120])
                cur["name"] = None

        parser = xml.parsers.expat.ParserCreate(namespace_separator="}")
        parser.StartElementHandler = start
        parser.EndElementHandler = end
        parser.CharacterDataHandler = chars
        with zf.open(model_name) as f:
            while True:
                data = f.read(1024 * 1024)
                parser.Parse(data, not data)
                if not data:
                    break

        unit = state["unit"]
        out.update(
            units=unit or "millimeter",
            units_source="3mf_model_unit_attribute" if unit else "3mf_specification_default",
            object_count=state["objects"], mesh_count=state["meshes"],
            vertex_count=state["vertices"], triangle_count=state["triangles"],
            build_item_count=state["items"], component_count=state["components"],
            bounding_box=None if not state["vertices"] else {
                "min": [_r(x) for x in mn], "max": [_r(x) for x in mx],
                "size": [_r(b - a) for a, b in zip(mn, mx)]},
        )
        out.update(classify_application(found.get("Application")))
        if found.get("Designer"):
            out["designer"] = found["Designer"]
        out.update(_threemf_project_info(zf, names))
        if "Metadata/slice_info.config" in names:
            with zf.open("Metadata/slice_info.config") as f:
                head = f.read(65536).decode("utf-8", errors="replace")
            out["slice_info_header"] = dict(_HEADER_ITEM.findall(head))
        return out


# --------------------------------------------------------------------------- G-code

_GCODE_WINDOW = 256 * 1024
_GCODE_KEYWORDS = ("filament", "time", "layer", "generated", "slicer", "printer", "nozzle", "weight", "cost")
_GCODE_KV = re.compile(r"^;\s*([A-Za-z][A-Za-z0-9 _\[\]\(\)/%.\-]{1,70}?)\s*[=:]\s*(.+?)\s*$")
_GCODE_GENERATOR = re.compile(r"^;\s*generated by\s+(.+?)\s*$", re.IGNORECASE)


def parse_gcode(stream: BinaryIO, size: int, limits: MetadataLimits) -> dict[str, Any]:
    head = stream.read(_GCODE_WINDOW)
    tail = b""
    if size > 2 * _GCODE_WINDOW:
        stream.seek(size - _GCODE_WINDOW)
        tail = stream.read(_GCODE_WINDOW)
    hints: dict[str, str] = {}
    generator = None
    for blob in (head, tail):
        for raw in blob.decode("utf-8", errors="replace").splitlines():
            if not raw.startswith(";"):
                continue
            g = _GCODE_GENERATOR.match(raw)
            if g and generator is None:
                generator = g.group(1)
            m = _GCODE_KV.match(raw)
            if m and any(k in m.group(1).lower() for k in _GCODE_KEYWORDS) and len(hints) < 60:
                hints.setdefault(m.group(1).strip(), m.group(2).strip())
    return {
        "inspected": True, "parser": "gcode", "generator": generator,
        "comment_hints": hints, "verified": False,
        "notes": ["values come from G-code comments and are UNVERIFIED hints, not slicer statistics"],
    }


# --------------------------------------------------------------------------- dispatch

PARSERS: dict[str, Callable[[BinaryIO, int, MetadataLimits], dict[str, Any]]] = {
    "stl": parse_stl,
    "obj": parse_obj,
    "threemf": parse_3mf,
    "gcode": parse_gcode,
}


def parser_available(registry: FormatRegistry, extension: str) -> bool:
    info = registry.lookup(extension)
    return bool(info and info.parser in PARSERS)


def extract_metadata(
    stream: BinaryIO, extension: str, size: int, limits: MetadataLimits, registry: FormatRegistry
) -> dict[str, Any]:
    """Extract metadata. The stream must be seekable and positioned at 0."""
    info = registry.lookup(extension)
    if info is None or info.parser is None:
        return {"inspected": False, "reason": "no_parser_for_extension"}
    fn = PARSERS.get(info.parser)
    if fn is None:
        return {"inspected": False, "reason": "parser_not_implemented", "parser": info.parser}
    return fn(stream, size, limits)
