"""Read what is on a build plate: objects, how many instances of each, and which plate each instance is on.

Sources: a Bambu Studio / OrcaSlicer 3MF project or sliced output, a plain 3MF, or a single mesh file (one object, one instance).
The Bambu layout was checked against Bambu Studio's own exporter source (src/libslic3r/Format/bbs_3mf.cpp, 2026-11-28):
  3D/3dmodel.model            <object id type="model"> with <components><component [p:path] objectid transform/> (one per part),
                              and <build><item objectid transform printable/> (one per instance)
  Metadata/model_settings.config   <object id><metadata key="name"/><part id subtype=normal_part|modifier_part|...> and
                              <plate><metadata key="plater_id"/><model_instance> object_id, instance_id, identify_id
  Metadata/slice_info.config  <plate><object identify_id name skipped/>
OrcaSlicer derives from Bambu Studio and is expected to write the same structure; it has not been checked here. Every value is
optional: anything missing is reported as unknown (None), never guessed, and a warning says what could not be read.
Geometry is measured, not trusted: triangle counts, volume and size come from the meshes themselves.
"""
from __future__ import annotations

import io
import logging
import xml.etree.ElementTree as ET
import xml.parsers.expat
import zipfile
from dataclasses import dataclass, field
from typing import Any, BinaryIO

import numpy as np

log = logging.getLogger("forge.plates")

MAX_MODEL_XML_BYTES = 768 * 1024 * 1024
MAX_CONFIG_BYTES = 32 * 1024 * 1024
MAX_COMPONENT_DEPTH = 5
UNIT_TO_MM = {"micron": 0.001, "millimeter": 1.0, "centimeter": 10.0, "inch": 25.4, "foot": 304.8, "meter": 1000.0}
NORMAL_SUBTYPES = {None, "normal_part"}          # modifiers, negative parts, support blockers/enforcers do not print as part of the object


class ProjectError(Exception):
    """The file cannot be read as a plate project (the message is shown to the user)."""


@dataclass
class MeshStats:
    triangles: int
    volume: float | None          # in the file's own units^3 (signed-tetrahedra sum, absolute value)
    bmin: tuple[float, float, float]
    bmax: tuple[float, float, float]


@dataclass
class PlateObject:
    object_id: int
    name: str
    triangles: int | None = None
    volume_mm3: float | None = None
    size_mm: tuple[float, float, float] | None = None    # bounding-box extents, sorted ascending (orientation-independent)
    parts: int = 0
    units_known: bool = True
    source: str = "3dmodel"

    @property
    def fill_ratio(self) -> float | None:
        """volume / bounding-box volume: unit-free, so objects can be compared even when the units are unknown."""
        if self.volume_mm3 is None or not self.size_mm or min(self.size_mm) <= 0:
            return None
        return self.volume_mm3 / (self.size_mm[0] * self.size_mm[1] * self.size_mm[2])


@dataclass
class PlateInstance:
    object_id: int
    instance_id: int
    plate_index: int
    identify_id: int | None = None
    printable: bool = True
    skipped: bool = False
    scale: float = 1.0          # cube root of the build item's transform determinant (1.0 = not scaled)


@dataclass
class Project:
    kind: str                                   # bambu_orca | 3mf | mesh
    objects: dict[int, PlateObject] = field(default_factory=dict)
    instances: list[PlateInstance] = field(default_factory=list)
    sliced_objects: dict[int, list[dict[str, Any]]] = field(default_factory=dict)   # plate -> [{identify_id, name, skipped}]
    warnings: list[str] = field(default_factory=list)

    def plate_indexes(self) -> list[int]:
        return sorted({i.plate_index for i in self.instances} | set(self.sliced_objects))


# ------------------------------------------------------------------------------------------------ 3dmodel.model

def _local(name: str) -> str:
    return name.rsplit("}", 1)[-1]


def _matrix(text: str | None) -> np.ndarray | None:
    """3MF transform: 12 numbers m00 m01 m02 m10 m11 m12 m20 m21 m22 m30 m31 m32 (row-vector convention)."""
    if not text:
        return None
    try:
        v = [float(x) for x in text.split()]
    except ValueError:
        return None
    if len(v) != 12:
        return None
    m = np.eye(4)
    m[:3, :3] = np.array(v[:9]).reshape(3, 3).T
    m[:3, 3] = v[9:]
    return m


def _mesh_stats(verts: list[float], tris: list[int]) -> MeshStats | None:
    if not tris or not verts:
        return None
    v = np.array(verts, dtype=np.float64).reshape(-1, 3)
    t = np.array(tris, dtype=np.int64).reshape(-1, 3)
    if t.min() < 0 or t.max() >= len(v):
        return None
    a, b, c = v[t[:, 0]], v[t[:, 1]], v[t[:, 2]]
    vol = abs(float(np.einsum("ij,ij->i", a, np.cross(b, c)).sum()) / 6.0)
    return MeshStats(len(t), vol, tuple(v.min(axis=0).tolist()), tuple(v.max(axis=0).tolist()))


@dataclass
class _RawObject:
    id: int
    name: str | None = None
    mesh: MeshStats | None = None
    components: list[tuple[str | None, int, np.ndarray | None]] = field(default_factory=list)   # (p:path, objectid, transform)


@dataclass
class _ModelFile:
    unit: str = "millimeter"
    objects: dict[int, _RawObject] = field(default_factory=dict)
    items: list[tuple[int, np.ndarray | None, bool, str | None]] = field(default_factory=list)  # (objectid, transform, printable, path)


def _parse_model(zf: zipfile.ZipFile, name: str) -> _ModelFile:
    info = zf.getinfo(name)
    if info.file_size > MAX_MODEL_XML_BYTES:
        raise ProjectError(f"{name} is larger than the safety limit")
    out = _ModelFile()
    state: dict[str, Any] = {"obj": None, "verts": [], "tris": [], "in_mesh": False}

    def start(tag: str, attrs: dict[str, str]) -> None:
        t = _local(tag)
        a = {_local(k): v for k, v in attrs.items()}
        if t == "model":
            out.unit = a.get("unit", "millimeter")
        elif t == "object":
            state["obj"] = _RawObject(int(a["id"]), a.get("name"))
            state["verts"], state["tris"] = [], []
        elif t == "mesh":
            state["in_mesh"] = True
        elif t == "vertex" and state["in_mesh"]:
            state["verts"].extend((float(a["x"]), float(a["y"]), float(a["z"])))
        elif t == "triangle" and state["in_mesh"]:
            state["tris"].extend((int(a["v1"]), int(a["v2"]), int(a["v3"])))
        elif t == "component" and state["obj"] is not None:
            state["obj"].components.append((a.get("path"), int(a["objectid"]), _matrix(a.get("transform"))))
        elif t == "item":
            out.items.append((int(a["objectid"]), _matrix(a.get("transform")), a.get("printable", "1") not in ("0", "false"), a.get("path")))

    def end(tag: str) -> None:
        t = _local(tag)
        if t == "mesh":
            state["in_mesh"] = False
            if state["obj"] is not None:
                state["obj"].mesh = _mesh_stats(state["verts"], state["tris"])
            state["verts"], state["tris"] = [], []
        elif t == "object" and state["obj"] is not None:
            out.objects[state["obj"].id] = state["obj"]
            state["obj"] = None

    parser = xml.parsers.expat.ParserCreate(namespace_separator="}")
    parser.StartElementHandler, parser.EndElementHandler = start, end
    try:
        with zf.open(name) as f:
            while True:
                data = f.read(1 << 20)
                parser.Parse(data, not data)
                if not data:
                    break
    except (xml.parsers.expat.ExpatError, KeyError, ValueError) as exc:
        raise ProjectError(f"{name} is not a valid 3MF model part: {exc}") from exc
    return out


def _tf_volume_scale(m: np.ndarray | None) -> float:
    return 1.0 if m is None else abs(float(np.linalg.det(m[:3, :3])))


def _tf_corners(bmin, bmax, m: np.ndarray | None) -> np.ndarray:
    c = np.array([[x, y, z, 1.0] for x in (bmin[0], bmax[0]) for y in (bmin[1], bmax[1]) for z in (bmin[2], bmax[2])])
    if m is not None:
        c = c @ m.T
    return c[:, :3]


# ------------------------------------------------------------------------------------------------ configs

def _read_xml(zf: zipfile.ZipFile, name: str, warnings: list[str]) -> ET.Element | None:
    if name not in zf.namelist():
        return None
    if zf.getinfo(name).file_size > MAX_CONFIG_BYTES:
        warnings.append(f"{name} is unexpectedly large; not read")
        return None
    try:
        return ET.fromstring(zf.read(name))
    except ET.ParseError as exc:
        warnings.append(f"{name} is not valid XML ({exc}); not read")
        return None


def _meta(el: ET.Element) -> dict[str, str]:
    return {m.get("key"): m.get("value") for m in el.findall("metadata") if m.get("key") is not None and m.get("value") is not None}


def _int(v: Any) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------------------------------------ public readers

def read_3mf(stream: BinaryIO) -> Project:
    try:
        zf = zipfile.ZipFile(stream)
    except zipfile.BadZipFile as exc:
        raise ProjectError("not a valid 3MF package") from exc
    with zf:
        names = {n.lower(): n for n in zf.namelist()}
        main = names.get("3d/3dmodel.model") or next((n for n in zf.namelist() if n.lower().endswith("3dmodel.model")), None)
        if main is None:
            raise ProjectError("the package has no 3D/3dmodel.model part")
        warnings: list[str] = []
        root_model = _parse_model(zf, main)
        files: dict[str, _ModelFile] = {main: root_model}
        unit_mm = UNIT_TO_MM.get(root_model.unit)
        if unit_mm is None:
            warnings.append(f"unknown unit {root_model.unit!r}; sizes and volumes left empty")

        ms = _read_xml(zf, "Metadata/model_settings.config", warnings)
        bambu = ms is not None
        names_by_obj: dict[int, str] = {}
        subtype: dict[tuple[int, int], str] = {}
        plates: dict[int, list[tuple[int, int, int | None]]] = {}
        if ms is not None:
            for o in ms.iter("object"):
                oid = _int(o.get("id"))
                if oid is None:
                    continue
                md = _meta(o)
                if md.get("name"):
                    names_by_obj[oid] = md["name"]
                for p in o.findall("part"):
                    pid = _int(p.get("id"))
                    if pid is not None:
                        subtype[(oid, pid)] = p.get("subtype") or "normal_part"
            for pl in ms.iter("plate"):
                pm = _meta(pl)
                idx = _int(pm.get("plater_id"))
                if idx is None:
                    continue
                rows = []
                for mi in pl.findall("model_instance"):
                    d = _meta(mi)
                    oid, iid = _int(d.get("object_id")), _int(d.get("instance_id"))
                    if oid is not None:
                        rows.append((oid, iid if iid is not None else 0, _int(d.get("identify_id"))))
                plates[idx] = rows

        def load_file(path: str | None) -> _ModelFile | None:
            if path is None:
                return root_model
            p = path.lstrip("/")
            actual = names.get(p.lower())
            if actual is None:
                warnings.append(f"component file {path} is missing from the package")
                return None
            if actual not in files:
                files[actual] = _parse_model(zf, actual)
            return files[actual]

        def measure(f: _ModelFile, oid: int, depth: int = 0, top: int | None = None) -> tuple[int, float, np.ndarray, np.ndarray, int] | None:
            """(triangles, volume_in_file_units3, bmin, bmax, parts) for normal parts of an object, transforms applied to the box."""
            o = f.objects.get(oid)
            if o is None or depth > MAX_COMPONENT_DEPTH:
                return None
            if o.mesh is not None and not o.components:
                m = o.mesh
                return m.triangles, m.volume or 0.0, np.array(m.bmin), np.array(m.bmax), 1
            tris, vol, parts = 0, 0.0, 0
            lo, hi = np.full(3, np.inf), np.full(3, -np.inf)
            for path, cid, tf in o.components:
                if top is not None and subtype.get((top, cid), "normal_part") not in NORMAL_SUBTYPES:
                    continue
                sub_file = load_file(path)
                if sub_file is None:
                    continue
                r = measure(sub_file, cid, depth + 1)
                if r is None:
                    continue
                t, v, bmin, bmax, n = r
                corners = _tf_corners(bmin, bmax, tf)
                lo, hi = np.minimum(lo, corners.min(axis=0)), np.maximum(hi, corners.max(axis=0))
                tris, vol, parts = tris + t, vol + v * _tf_volume_scale(tf), parts + n
            if parts == 0:
                return None
            return tris, vol, lo, hi, parts

        project = Project(kind="bambu_orca" if bambu else "3mf", warnings=warnings)
        for oid, o in root_model.objects.items():
            r = measure(root_model, oid, 0, oid if bambu else None)
            obj = PlateObject(oid, names_by_obj.get(oid) or o.name or f"object {oid}", source="3dmodel")
            if r is None:
                project.warnings.append(f"object {oid} ({obj.name}) has no readable geometry")
            else:
                tris, vol, lo, hi, parts = r
                obj.triangles, obj.parts = tris, parts
                if unit_mm is not None:
                    obj.volume_mm3 = vol * unit_mm ** 3
                    obj.size_mm = tuple(sorted(((hi - lo) * unit_mm).tolist()))
                else:
                    obj.units_known = False
            project.objects[oid] = obj

        # instances: one build item = one instance; instance ids count per object in build order
        seen: dict[int, int] = {}
        items: dict[tuple[int, int], tuple[bool, float]] = {}
        for oid, tf, printable, _path in root_model.items:
            iid = seen.get(oid, 0)
            seen[oid] = iid + 1
            items[(oid, iid)] = (printable, _tf_volume_scale(tf) ** (1 / 3))
        sl = _read_xml(zf, "Metadata/slice_info.config", warnings)
        skipped_ids: set[int] = set()
        if sl is not None:
            for pl in sl.iter("plate"):
                idx = _int(_meta(pl).get("index")) or 1
                rows = []
                for o in pl.findall("object"):
                    rows.append({"identify_id": _int(o.get("identify_id")), "name": o.get("name"), "skipped": o.get("skipped") == "true"})
                    if o.get("skipped") == "true" and _int(o.get("identify_id")) is not None:
                        skipped_ids.add(_int(o.get("identify_id")))
                project.sliced_objects[idx] = rows
        if plates:
            for idx, rows in plates.items():
                for oid, iid, ident in rows:
                    printable, scale = items.get((oid, iid), (True, 1.0))
                    project.instances.append(PlateInstance(oid, iid, idx, ident, printable, ident in skipped_ids if ident is not None else False, scale))
        else:
            for (oid, iid), (printable, scale) in sorted(items.items()):
                project.instances.append(PlateInstance(oid, iid, 1, None, printable, False, scale))
            if bambu:
                project.warnings.append("model_settings.config lists no plates; all build items are treated as plate 1")
        for inst in project.instances:
            if inst.object_id not in project.objects:
                project.warnings.append(f"plate {inst.plate_index} refers to object {inst.object_id}, which is not in the model")
        if sl is not None and plates:
            for idx, rows in project.sliced_objects.items():
                n_cfg = sum(1 for i in project.instances if i.plate_index == idx)
                if rows and n_cfg and len(rows) != n_cfg:
                    project.warnings.append(f"plate {idx}: slice_info lists {len(rows)} objects but model_settings lists {n_cfg}")
        if not project.objects and any(n.endswith(".gcode") for n in names):
            # seen on a real Bambu Studio 02.09 "gcode.3mf" export: G-code, thumbnails and slice_info, but an empty <resources/> and <build/>
            project.warnings.append("this 3MF holds G-code and slicer statistics but no model geometry (a sliced 'gcode.3mf' export), so objects and "
                                    "instances cannot be counted from it; use the matching project 3MF for that")
        return project


def read_mesh_asset(name: str, meta: dict[str, Any] | None, assume_unit: str | None) -> Project:
    """One object, one instance, from what the scanner already measured. STL/OBJ units are unknown unless the operator says."""
    meta = meta or {}
    stem = name.rsplit(".", 1)[0]
    size = (meta.get("bounding_box") or {}).get("size")
    unit = meta.get("units")
    unit_mm = UNIT_TO_MM.get({"mm": "millimeter", "cm": "centimeter", "in": "inch"}.get(assume_unit or "", unit if unit not in (None, "unknown") else ""), None)
    obj = PlateObject(1, stem, triangles=meta.get("triangle_count"), source="asset", units_known=unit_mm is not None)
    if unit_mm is not None and isinstance(size, list) and len(size) == 3:
        obj.size_mm = tuple(sorted(float(x) * unit_mm for x in size))
        if isinstance(meta.get("volume"), (int, float)):
            obj.volume_mm3 = float(meta["volume"]) * unit_mm ** 3
    elif isinstance(size, list) and len(size) == 3:
        obj.size_mm = tuple(sorted(float(x) for x in size))      # unitless: only ratios are compared
        if isinstance(meta.get("volume"), (int, float)):
            obj.volume_mm3 = float(meta["volume"])
    return Project(kind="mesh", objects={1: obj}, instances=[PlateInstance(1, 0, 1)],
                   warnings=[] if unit_mm is not None else ["the mesh's units are unknown; only shape proportions are compared"])
