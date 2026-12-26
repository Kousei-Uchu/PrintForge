"""Scene geometry for the assisted-mode viewer: per-object triangles (object space, millimetres) plus one 4x4 placement per build item.

This is a *picture to click on*, not a measurement. Large meshes are thinned by stride (flagged `decimated`), modifier / negative /
support-blocker parts are left out like the slicer leaves them out, and unknown units are assumed to be millimetres with a warning.
Bambu/Orca layout follows app.services.plates.project (see its docstring). Nothing here modifies a file.
"""
from __future__ import annotations

import base64
import hashlib
import json
from collections import OrderedDict
import xml.etree.ElementTree as ET
import xml.parsers.expat
import zipfile
from dataclasses import dataclass, field
from typing import Any, BinaryIO

import numpy as np

from app.services.assisted import shells as shell_mod
from app.services.plates import project as pj
from app.services.vision import render

MAX_DEPTH = 5


class SceneError(Exception):
    """The file cannot be turned into a scene (the message is shown to the user)."""


@dataclass
class _Obj:
    verts: np.ndarray | None = None          # (n,3) float64
    tris: np.ndarray | None = None           # (m,3) int64
    components: list[tuple[str | None, int, np.ndarray | None]] = field(default_factory=list)
    paint: dict[str, int] = field(default_factory=dict)       # Bambu/Orca per-triangle `paint_color` code -> triangles carrying it
    paint_idx: list[int] = field(default_factory=list)        # triangle index of each painted triangle (same order as paint_codes)
    paint_codes: list[str] = field(default_factory=list)


@dataclass
class _File:
    unit: str = "millimeter"
    objects: dict[int, _Obj] = field(default_factory=dict)
    items: list[tuple[int, np.ndarray | None, bool]] = field(default_factory=list)


def _parse(zf: zipfile.ZipFile, name: str) -> _File:
    if zf.getinfo(name).file_size > pj.MAX_MODEL_XML_BYTES:
        raise SceneError(f"{name} is larger than the safety limit")
    out = _File()
    st: dict[str, Any] = {"id": None, "v": [], "t": [], "mesh": False, "comps": [], "paint": {}, "pidx": [], "pcodes": []}

    def start(tag: str, attrs: dict[str, str]) -> None:
        t = pj._local(tag)
        a = {pj._local(k): v for k, v in attrs.items()}
        if t == "model":
            out.unit = a.get("unit", "millimeter")
        elif t == "object":
            st["id"], st["v"], st["t"], st["comps"], st["paint"], st["pidx"], st["pcodes"] = int(a["id"]), [], [], [], {}, [], []
        elif t == "mesh":
            st["mesh"] = True
        elif t == "vertex" and st["mesh"]:
            st["v"].extend((float(a["x"]), float(a["y"]), float(a["z"])))
        elif t == "triangle" and st["mesh"]:
            st["t"].extend((int(a["v1"]), int(a["v2"]), int(a["v3"])))
            if a.get("paint_color"):
                st["pidx"].append(len(st["t"]) // 3 - 1)
                st["pcodes"].append(a["paint_color"])
                st["paint"][a["paint_color"]] = st["paint"].get(a["paint_color"], 0) + 1
        elif t == "component" and st["id"] is not None:
            st["comps"].append((a.get("path"), int(a["objectid"]), pj._matrix(a.get("transform"))))
        elif t == "item":
            out.items.append((int(a["objectid"]), pj._matrix(a.get("transform")), a.get("printable", "1") not in ("0", "false")))

    def end(tag: str) -> None:
        t = pj._local(tag)
        if t == "mesh":
            st["mesh"] = False
        elif t == "object" and st["id"] is not None:
            o = _Obj(components=list(st["comps"]), paint=dict(st["paint"]), paint_idx=list(st["pidx"]), paint_codes=list(st["pcodes"]))
            if st["t"]:
                v = np.array(st["v"], dtype=np.float64).reshape(-1, 3)
                tr = np.array(st["t"], dtype=np.int64).reshape(-1, 3)
                if len(v) and tr.min() >= 0 and tr.max() < len(v):
                    o.verts, o.tris = v, tr
            out.objects[st["id"]] = o
            st["id"] = None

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
        raise SceneError(f"{name} is not a valid 3MF model part: {exc}") from exc
    return out


def _apply(tris: np.ndarray, m: np.ndarray | None) -> np.ndarray:
    if m is None:
        return tris
    return tris @ m[:3, :3].T + m[:3, 3]


def _read_config(zf: zipfile.ZipFile, name: str) -> ET.Element | None:
    if name not in zf.namelist() or zf.getinfo(name).file_size > pj.MAX_CONFIG_BYTES:
        return None
    try:
        return ET.fromstring(zf.read(name))
    except ET.ParseError:
        return None


def paint_extruder(code: str) -> int | None:
    """Filament number (1-based) for a *simple* Bambu/Orca `paint_color` code, else None (a split/subdivided region).
    '4' = filament 1, '8' = filament 2, 'xC' = filament 3 + x (hex), e.g. '0C' = 3, '1C' = 4. From the slicers' serialisation of an unsplit
    triangle, read off one real Bambu Studio 02.07 project; not confirmed against every slicer version (DECISIONS D38)."""
    if code == "4":
        return 1
    if code == "8":
        return 2
    if len(code) == 2 and code[1].upper() == "C":
        try:
            return 3 + int(code[0], 16)
        except ValueError:
            return None
    return None


def paint_dominant(code: str | None) -> int:
    """The filament number (1-based) that covers most of one triangle, 0 when the triangle is unpainted or the code cannot be read (D87).

    Reads the whole split tree (hex nibbles, last character first: a leaf's top two bits are its state, 3 meaning 'add the next nibble to 3'; the low two
    bits of a split node count its children minus one) and weighs each leaf by its share, children counted as equal shares. Used by the render scene
    so a split (subdivided) triangle takes the colour that covers most of it instead of the object's default; it is a stand-in for the true sub-triangle
    layout, which Forge does not decode. Not used for slicing."""
    if not code:
        return 0
    try:
        nib = [int(c, 16) for c in reversed(code)]
        pos, counts = 0, {}

        def walk(weight: float) -> None:
            nonlocal pos
            n = nib[pos]
            pos += 1
            split = n & 3
            if split == 0:
                state = n >> 2
                if state == 3:
                    state = 3 + nib[pos]
                    pos += 1
                counts[state] = counts.get(state, 0.0) + weight
            else:
                for _ in range(split + 1):
                    walk(weight / (split + 1))

        walk(1.0)
        return int(max(counts, key=counts.get)) if counts else 0
    except (ValueError, IndexError):
        return 0


def _paint_children(tri: np.ndarray, sides: int, special: int) -> list[np.ndarray]:
    """Sub-triangles of one split, in Bambu/Orca's child order (TriangleSelector)."""
    v0, v1, v2 = (tri[(special + k) % 3] for k in range(3))
    if sides == 1:
        m12 = (v1 + v2) / 2
        return [np.array([v0, v1, m12]), np.array([m12, v2, v0])]
    if sides == 2:
        m01, m02 = (v0 + v1) / 2, (v0 + v2) / 2
        return [np.array([v0, m01, m02]), np.array([m01, v1, m02]), np.array([v1, v2, m02])]
    m01, m12, m20 = (v0 + v1) / 2, (v1 + v2) / 2, (v2 + v0) / 2
    return [np.array([v0, m01, m20]), np.array([m01, v1, m12]), np.array([m12, v2, m20]), np.array([m01, m12, m20])]


def paint_subtriangles(code: str | None, tri: np.ndarray) -> list[tuple[np.ndarray, int]]:
    """Sub-triangles of one painted triangle (3x3) with the filament state each carries (0 = unpainted/default).
    Decodes Bambu/Orca's split tree so subdivided paint regions become real geometry, not a dominant-colour guess."""
    if not code:
        return [(tri, 0)]
    try:
        nib = [int(c, 16) for c in reversed(code)]
    except ValueError:
        return [(tri, 0)]
    pos = 0
    out: list[tuple[np.ndarray, int]] = []
    stack = [np.asarray(tri, dtype=np.float64)]
    while stack:
        t = stack.pop()
        if pos >= len(nib):
            out.append((t, 0))
            continue
        n = nib[pos]; pos += 1
        split = n & 3
        if split == 0:
            state = n >> 2
            if state == 3:
                if pos < len(nib):
                    group = nib[pos]; pos += 1
                    if group == 0xF:
                        state = 3 + 15
                        while pos < len(nib):
                            group = nib[pos]; pos += 1
                            if group == 0xF:
                                state += 15
                                continue
                            state += group
                            break
                    else:
                        state = 3 + group
            out.append((t, int(state)))
        else:
            special = n >> 2
            # stream gives children last-first; push forward so last is popped/read first
            stack.extend(_paint_children(t, split, special))
    return out or [(tri, 0)]


def paint_area(tris_mm: np.ndarray, idx: list[int], codes: list[str]) -> dict[str, Any]:
    """Surface area (mm2) of a part by painted filament. Only triangles whose code is a *simple* whole-triangle code are attributed to a filament;
    split (subdivided) triangles are reported as `split_mm2` and NOT apportioned (how their children are laid out is not decoded, and Forge does not guess).
    `unpainted_mm2` is every triangle with no paint code. Surface area is not volume or material: a share of area is only a rough guide."""
    a, b, c = tris_mm[:, 0], tris_mm[:, 1], tris_mm[:, 2]
    area = np.linalg.norm(np.cross(b - a, c - a), axis=1) / 2.0
    total = float(area.sum())
    by: dict[int, float] = {}
    split = 0.0
    painted = np.zeros(len(area), bool)
    for i, code in zip(idx, codes):
        if i < 0 or i >= len(area):
            continue
        painted[i] = True
        e = paint_extruder(code)
        if e is None:
            split += float(area[i])
        else:
            by[e] = by.get(e, 0.0) + float(area[i])
    return {"total_mm2": round(total, 2), "unpainted_mm2": round(float(area[~painted].sum()), 2), "split_mm2": round(split, 2),
            "by_filament_mm2": {str(k): round(v, 2) for k, v in sorted(by.items())}}


def merge_paint_area(items: list[dict[str, Any] | None]) -> dict[str, Any] | None:
    items = [i for i in items if i]
    if not items:
        return None
    by: dict[str, float] = {}
    for i in items:
        for k, v in i["by_filament_mm2"].items():
            by[k] = by.get(k, 0.0) + v
    return {"total_mm2": round(sum(i["total_mm2"] for i in items), 2), "unpainted_mm2": round(sum(i["unpainted_mm2"] for i in items), 2),
            "split_mm2": round(sum(i["split_mm2"] for i in items), 2), "by_filament_mm2": {k: round(v, 2) for k, v in sorted(by.items(), key=lambda x: int(x[0]))}}


def summarise_paint(paint: dict[str, int]) -> dict[str, Any]:
    """{"triangles": n, "by_filament": {number: triangles}, "split_triangles": n} from raw code counts."""
    by: dict[int, int] = {}
    split = 0
    for code, n in paint.items():
        e = paint_extruder(code)
        if e is None:
            split += n
        else:
            by[e] = by.get(e, 0) + n
    return {"triangles": int(sum(paint.values())), "by_filament": {str(k): int(v) for k, v in sorted(by.items())}, "split_triangles": int(split)}


def _paint_of(f: _File, oid: int, depth: int = 0) -> dict[str, int]:
    o = f.objects.get(oid)
    if o is None or depth > MAX_DEPTH:
        return {}
    return dict(o.paint)


def read_project_settings_raw(zf: zipfile.ZipFile) -> bytes | None:
    """The file's own `Metadata/project_settings.config` exactly as saved (the print, printer and filament settings the owner chose in the slicer),
    or None when the file has none. Read-only; it is copied into the slicing plate so the slicer uses the file's settings (0.45.0)."""
    name = next((n for n in zf.namelist() if n.lower() == "metadata/project_settings.config"), None)
    if name is None or zf.getinfo(name).file_size > pj.MAX_CONFIG_BYTES:
        return None
    try:
        data = zf.read(name)
        json.loads(data)                  # only carry it across when it really is the JSON the slicers write
    except (ValueError, UnicodeDecodeError):
        return None
    return data


def read_project_info(zf: zipfile.ZipFile) -> dict[str, Any]:
    """Filaments / printer of a Bambu or Orca project 3MF from Metadata/project_settings.config (JSON). {} when absent. Read-only."""
    name = next((n for n in zf.namelist() if n.lower() == "metadata/project_settings.config"), None)
    if name is None or zf.getinfo(name).file_size > pj.MAX_CONFIG_BYTES:
        return {}
    try:
        d = json.loads(zf.read(name))
    except (ValueError, UnicodeDecodeError):
        return {}
    if not isinstance(d, dict):
        return {}

    def lst(key: str) -> list[Any]:
        v = d.get(key)
        return v if isinstance(v, list) else []

    def at(seq: list[Any], i: int) -> Any:
        return seq[i] if i < len(seq) else None

    def num(v: Any) -> float | None:
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    cols, types, dens, ids, vend = (lst("filament_colour"), lst("filament_type"), lst("filament_density"), lst("filament_settings_id"),
                                    lst("filament_vendor"))
    fil = [{"number": i + 1, "colour": at(cols, i), "type": at(types, i), "density_g_cm3": num(at(dens, i)), "settings_id": at(ids, i),
            "vendor": at(vend, i)} for i in range(len(cols))]
    nozzle = lst("nozzle_diameter")
    return {"filaments": fil, "printer_model": d.get("printer_model"), "printer_settings_id": d.get("printer_settings_id"),
            "bed": lst("printable_area"), "printable_height": num(d.get("printable_height")), "nozzle_mm": num(at(nozzle, 0)),
            "layer_height": num(d.get("layer_height")), "process": d.get("print_settings_id")}


def encode_tris(tris: np.ndarray) -> str:
    return base64.b64encode(np.ascontiguousarray(tris, dtype="<f4").tobytes()).decode("ascii")


def decode_tris(text: str) -> np.ndarray:
    return np.frombuffer(base64.b64decode(text), dtype="<f4").reshape(-1, 3, 3)


def _thin(tris: np.ndarray, budget: int) -> tuple[np.ndarray, bool]:
    if len(tris) <= budget:
        return tris, False
    return tris[np.linspace(0, len(tris) - 1, budget).astype(np.int64)], True


# --- shells as parts (D55) -------------------------------------------------------------------------------------------------------------
MIN_SHELL_TRIS = 12           # a loose piece smaller than this is a speck and stays with the biggest shell
_SHELL_CACHE: OrderedDict[str, list[np.ndarray] | None] = OrderedDict()


def _shell_groups(block: np.ndarray) -> list[np.ndarray] | None:
    """Triangle indices (into `block`) of each shell of at least MIN_SHELL_TRIS triangles, in order of first appearance (specks join the biggest
    shell), or None when the block is a single shell. Cached by content, because the same file is loaded many times."""
    if len(block) < 2 * MIN_SHELL_TRIS:
        return None
    key = hashlib.blake2b(np.ascontiguousarray(block).tobytes(), digest_size=16).hexdigest()
    if key in _SHELL_CACHE:
        _SHELL_CACHE.move_to_end(key)
        return _SHELL_CACHE[key]
    lab = shell_mod.shell_labels(block)
    counts = np.bincount(lab)
    big = np.flatnonzero(counts >= MIN_SHELL_TRIS)
    res: list[np.ndarray] | None = None
    if len(big) > 1:
        remap = np.where(counts >= MIN_SHELL_TRIS, np.arange(len(counts)), big[np.argmax(counts[big])])
        lab2 = remap[lab]
        res = [np.flatnonzero(lab2 == i) for i in big]
    _SHELL_CACHE[key] = res
    while len(_SHELL_CACHE) > 8:
        _SHELL_CACHE.popitem(last=False)
    return res


def _shells_to_parts(g: np.ndarray, rec: list[dict[str, Any]], unit_mm: float) -> tuple[np.ndarray, list[dict[str, Any]]]:
    """A part that is really several separate shells (a chain, snake or mail modelled as one mesh) becomes one part per shell, so joints, loose
    parts and the viewer treat each link as a piece. A shell's part id is `part_id * 10000 + k`; the part's triangles are reordered so each shell
    is contiguous (the part's paint codes move with them). Parts that are one shell are left exactly as they were (ids stay stable)."""
    out: list[dict[str, Any]] = []
    blocks: list[np.ndarray] = []
    running = 0
    for r in rec:
        if r["ignored"] or r["count"] <= 0:
            out.append({**r, "start": running})
            continue
        block = g[r["start"]:r["start"] + r["count"]]
        groups = _shell_groups(block)
        if groups is None:
            out.append({**r, "start": running})
            blocks.append(block)
            running += len(block)
            continue
        owner = np.full(len(block), -1, dtype=np.int64)
        local = np.zeros(len(block), dtype=np.int64)
        for k, idx in enumerate(groups):
            owner[idx] = k
            local[idx] = np.arange(len(idx))
        pidx, pcodes = r.get("paint_idx") or [], r.get("paint_codes") or []
        per_idx: list[list[int]] = [[] for _ in groups]
        per_code: list[list[str]] = [[] for _ in groups]
        for i, code in zip(pidx, pcodes):
            if 0 <= i < len(block) and owner[i] >= 0:
                per_idx[owner[i]].append(int(local[i]))
                per_code[owner[i]].append(code)
        sidx, scodes = r.get("scene_paint_idx") or [], r.get("scene_paint_codes") or []
        s_idx: list[list[int]] = [[] for _ in groups]
        s_code: list[list[str]] = [[] for _ in groups]
        for i, code in zip(sidx, scodes):
            if 0 <= i < len(block) and owner[i] >= 0:
                s_idx[owner[i]].append(int(local[i]))
                s_code[owner[i]].append(code)
        base = r["name"] or f"part {r['part_id']}"
        for k, idx in enumerate(groups):
            sub = block[idx]
            painted: dict[str, int] = {}
            for code in per_code[k]:
                painted[code] = painted.get(code, 0) + 1
            out.append({**r, "part_id": r["part_id"] * 10000 + k, "name": f"{base} / shell {k + 1}", "start": running, "count": len(sub),
                        "painted": painted, "paint_idx": per_idx[k], "paint_codes": per_code[k],
                        "scene_paint_idx": s_idx[k], "scene_paint_codes": s_code[k],
                        "painted_area": paint_area(sub * unit_mm, per_idx[k], per_code[k]) if per_idx[k] else None,
                        "shell_of": r["part_id"], "shell": k})
            blocks.append(sub)
            running += len(sub)
    return (np.concatenate(blocks) if blocks else g), out


def read_scene(stream: BinaryIO, extension: str, size_bytes: int, *, max_total_tris: int = 60_000) -> dict[str, Any]:
    """Return {kind, objects:[{object_id,name,triangles,shown_triangles,decimated,size_mm,tris_b64}], instances:[{object_id,instance_id,plate,matrix}],
    plates:[int], warnings:[str]}. `matrix` is 16 numbers, row-major 4x4, column-vector convention, translation already in mm."""
    parts: dict[int, list[dict[str, Any]]] = {}
    info: dict[str, Any] = {}
    kind, objs, placements, warnings = load_objects(stream, extension, size_bytes, max_total_tris=max_total_tris, parts_out=parts, info_out=info)
    return _assemble(kind, objs, placements, warnings, max_total_tris, parts, info)


def load_objects(stream: BinaryIO, extension: str, size_bytes: int, *, max_total_tris: int = 5_000_000,
                 parts_out: dict[int, list[dict[str, Any]]] | None = None, info_out: dict[str, Any] | None = None,
                 paint_out: dict[int, list[str | None]] | None = None, shells_as_parts: bool = True,
                 scene_paint_out: dict[int, list[str | None]] | None = None) -> tuple[str, dict[int, tuple[str, np.ndarray, int]], list[tuple[int, int, int, np.ndarray]], list[str]]:
    """(kind, {object_id: (name, (n,3,3) triangles in object space, mm), triangle_count}, [(object_id, instance_id, plate, 4x4 mm matrix)], warnings).
    Not thinned (up to `max_total_tris`); the slicing plate is built from this, the viewer from `read_scene`.
    `parts_out`, if given, is filled with {object_id: [{part_id, name, subtype, ignored, start, count, painted}]}: the object's parts in the order
    they are concatenated in its triangle array (`start`/`count` index that array; non-printing parts have `ignored` and no triangles).
    `info_out` gets the project's filaments/printer ({} when the file has none) under "project"."""
    ext = extension.lower().lstrip(".")
    if ext != "3mf":
        try:
            loaded = render.load_mesh(stream, ext, size_bytes, max_total_tris)
        except render.RenderError as exc:
            raise SceneError(str(exc)) from exc
        tris = loaded.triangles.astype(np.float64)
        warnings = ["STL/OBJ files have no units; shown as millimetres"] if ext in ("stl", "obj") else []
        if parts_out is not None:
            parts_out[1] = [{"part_id": 1, "name": "model", "subtype": "normal_part", "ignored": False, "start": 0, "count": len(tris), "painted": {}}]
        return "mesh", {1: ("model", tris, loaded.total)}, [(1, 0, 1, np.eye(4))], warnings

    try:
        zf = zipfile.ZipFile(stream)
    except zipfile.BadZipFile as exc:
        raise SceneError("not a valid 3MF package") from exc
    with zf:
        names = {n.lower(): n for n in zf.namelist()}
        main = names.get("3d/3dmodel.model") or next((n for n in zf.namelist() if n.lower().endswith("3dmodel.model")), None)
        if main is None:
            raise SceneError("the package has no 3D/3dmodel.model part")
        warnings: list[str] = []
        root = _parse(zf, main)
        files = {main: root}
        unit_mm = pj.UNIT_TO_MM.get(root.unit)
        if unit_mm is None:
            unit_mm = 1.0
            warnings.append(f"unknown unit {root.unit!r}; shown as millimetres")

        ms = _read_config(zf, "Metadata/model_settings.config")
        bambu = ms is not None
        obj_names: dict[int, str] = {}
        part_names: dict[tuple[int, int], str] = {}
        subtype: dict[tuple[int, int], str] = {}
        obj_extruder: dict[int, int] = {}                        # object id -> its own default filament (1-based), when the file says
        part_extruder: dict[tuple[int, int], int] = {}
        plates: dict[int, list[tuple[int, int]]] = {}
        if ms is not None:
            for o in ms.iter("object"):
                oid = pj._int(o.get("id"))
                if oid is None:
                    continue
                md = pj._meta(o)
                if md.get("name"):
                    obj_names[oid] = md["name"]
                ex = pj._int(md.get("extruder"))
                if ex and ex > 0:
                    obj_extruder[oid] = ex
                for p in o.findall("part"):
                    pid = pj._int(p.get("id"))
                    if pid is not None:
                        pex = pj._int(pj._meta(p).get("extruder"))
                        if pex and pex > 0:
                            part_extruder[(oid, pid)] = pex
                        subtype[(oid, pid)] = p.get("subtype") or "normal_part"
                        pn = pj._meta(p).get("name")
                        if pn:
                            part_names[(oid, pid)] = pn
            for pl in ms.iter("plate"):
                idx = pj._int(pj._meta(pl).get("plater_id"))
                if idx is None:
                    continue
                rows = []
                for mi in pl.findall("model_instance"):
                    d = pj._meta(mi)
                    oid, iid = pj._int(d.get("object_id")), pj._int(d.get("instance_id"))
                    if oid is not None:
                        rows.append((oid, iid if iid is not None else 0))
                plates[idx] = rows

        def load_file(path: str | None) -> _File | None:
            if path is None:
                return root
            actual = names.get(path.lstrip("/").lower())
            if actual is None:
                warnings.append(f"component file {path} is missing from the package")
                return None
            if actual not in files:
                files[actual] = _parse(zf, actual)
            return files[actual]

        def geometry(f: _File, oid: int, depth: int = 0, top: int | None = None, rec: list[dict[str, Any]] | None = None) -> np.ndarray | None:
            o = f.objects.get(oid)
            if o is None or depth > MAX_DEPTH:
                return None
            if o.verts is not None and not o.components:
                if rec is not None:
                    rec.append({"part_id": 1, "name": None, "subtype": "normal_part", "ignored": False, "start": 0, "count": len(o.tris),
                                "painted": dict(o.paint), "paint_idx": o.paint_idx, "paint_codes": o.paint_codes, "painted_area": paint_area(o.verts[o.tris] * unit_mm, o.paint_idx, o.paint_codes) if o.paint_idx else None})
                return o.verts[o.tris]
            parts = []
            running = 0
            for path, cid, tf in o.components:
                st_ = subtype.get((top, cid), "normal_part") if top is not None else "normal_part"
                if top is not None and st_ not in pj.NORMAL_SUBTYPES:
                    if rec is not None:
                        r_ = {"part_id": cid, "name": part_names.get((top, cid)), "subtype": st_, "ignored": True, "start": running, "count": 0,
                              "painted": {}}
                        if st_ == "negative_part":
                            # kept (object space) so the slicing plate can hand the hole to the slicer; not drawn and not counted (D49)
                            nsub = load_file(path)
                            ng = geometry(nsub, cid, depth + 1) if nsub is not None else None
                            if ng is not None and len(ng):
                                r_["negative_tris"] = _apply(ng, tf)
                        rec.append(r_)
                    continue
                sub = load_file(path)
                if sub is None:
                    continue
                g = geometry(sub, cid, depth + 1)
                if g is not None:
                    g = _apply(g, tf)
                    parts.append(g)
                    if rec is not None:
                        rec.append({"part_id": cid, "name": part_names.get((top, cid)) if top is not None else None, "subtype": st_, "ignored": False,
                                    "start": running, "count": len(g), "painted": _paint_of(sub, cid),
                                        "paint_mirrored": bool(tf is not None and np.linalg.det(tf[:3, :3]) < 0 and cid in sub.objects and sub.objects[cid].paint_idx),
                                        "paint_idx": [] if (tf is not None and np.linalg.det(tf[:3, :3]) < 0) or cid not in sub.objects else sub.objects[cid].paint_idx,
                                        "paint_codes": [] if (tf is not None and np.linalg.det(tf[:3, :3]) < 0) or cid not in sub.objects else sub.objects[cid].paint_codes,
                                        "scene_paint_idx": sub.objects[cid].paint_idx if cid in sub.objects else [],     # for the render scene only (D87): kept for mirrored parts too
                                        "scene_paint_codes": sub.objects[cid].paint_codes if cid in sub.objects else [],
                                        "painted_area": (paint_area(g * unit_mm, sub.objects[cid].paint_idx, sub.objects[cid].paint_codes)
                                                         if cid in sub.objects and sub.objects[cid].paint_idx else None)})
                    running += len(g)
            return np.concatenate(parts) if parts else None

        used = {oid for oid, _tf, _p in root.items}
        objs: dict[int, tuple[str, np.ndarray, int]] = {}
        for oid in sorted(root.objects):
            if used and oid not in used:
                continue          # a component source object that is not itself on the build plate
            rec: list[dict[str, Any]] = []
            g = geometry(root, oid, 0, oid if bambu else None, rec)
            if g is None or not len(g):
                warnings.append(f"object {oid} has no readable geometry")
                continue
            if shells_as_parts:
                g, rec = _shells_to_parts(g, rec, unit_mm)
            name = obj_names.get(oid) or f"object {oid}"
            objs[oid] = (name, g * unit_mm, len(g))
            if parts_out is not None:
                parts_out[oid] = rec
            if paint_out is not None and any(r.get("paint_idx") for r in rec):
                arr: list[str | None] = [None] * len(g)
                for r in rec:
                    for i, code in zip(r.get("paint_idx") or [], r.get("paint_codes") or []):
                        if 0 <= r["start"] + i < len(arr):
                            arr[r["start"] + i] = code
                paint_out[oid] = arr
            if scene_paint_out is not None and any(r.get("scene_paint_idx") for r in rec):     # every painted triangle's code, mirrored parts included (D87)
                sarr: list[str | None] = [None] * len(g)
                for r in rec:
                    for i, code in zip(r.get("scene_paint_idx") or [], r.get("scene_paint_codes") or []):
                        if 0 <= r["start"] + i < len(sarr):
                            sarr[r["start"] + i] = code
                scene_paint_out[oid] = sarr
            mir = [r for r in rec if r.get("paint_mirrored")]
            if mir:
                warnings.append(f"object {oid} ({name}): {len(mir)} painted part(s) are mirrored in the file, which changes triangle winding and invalidates "
                                f"split paint codes; their paint is not carried")
            ign = [r for r in rec if r["ignored"]]
            if ign:
                what = ", ".join(f"{r['subtype']}{' ' + repr(r['name']) if r['name'] else ''}" for r in ign[:4])
                warnings.append(f"object {oid} ({name}) has {len(ign)} part(s) that are not printed as solid parts and are not shown ({what}): "
                                f"modifiers, negative parts (holes) and support blockers change what the slicer prints, so the printed object can "
                                f"differ from the picture")
        seen: dict[int, int] = {}
        items: dict[tuple[int, int], np.ndarray | None] = {}
        for oid, tf, _printable in root.items:
            iid = seen.get(oid, 0)
            seen[oid] = iid + 1
            items[(oid, iid)] = tf
        placements: list[tuple[int, int, int, np.ndarray]] = []

        def mm_matrix(tf: np.ndarray | None) -> np.ndarray:
            m = np.eye(4) if tf is None else tf.copy()
            m[:3, 3] *= unit_mm
            return m

        if plates:
            for idx, rows in sorted(plates.items()):
                for oid, iid in rows:
                    if oid in objs and (oid, iid) in items:
                        placements.append((oid, iid, idx, mm_matrix(items[(oid, iid)])))
        else:
            for (oid, iid), tf in sorted(items.items()):
                if oid in objs:
                    placements.append((oid, iid, 1, mm_matrix(tf)))
        if not placements and objs:
            warnings.append("the file lists no placements; objects are shown where they are defined")
            placements = [(oid, 0, 1, np.eye(4)) for oid in objs]
        if not objs:
            raise SceneError("the file has no readable geometry")
        if info_out is not None:
            info_out["project"] = read_project_info(zf) if bambu else {}
            info_out["project_settings_raw"] = read_project_settings_raw(zf) if bambu else None
            info_out["object_extruder"] = dict(obj_extruder)
            # parts whose own extruder differs from their object's: the plate gives one extruder per object, so these cannot be reproduced
            info_out["part_extruder_differs"] = sorted({oid for (oid, _pid), e in part_extruder.items() if e != obj_extruder.get(oid, 1)})
        return ("bambu_orca" if bambu else "3mf"), objs, placements, warnings


def _assemble(kind: str, objs: dict[int, tuple[str, np.ndarray, int]], placements: list[tuple[int, int, int, np.ndarray]],
              warnings: list[str], max_total_tris: int, parts_in: dict[int, list[dict[str, Any]]] | None = None,
              info: dict[str, Any] | None = None) -> dict[str, Any]:
    total = sum(len(g) for _n, g, _t in objs.values()) or 1
    out_objs = []
    for oid, (name, g, tri_count) in objs.items():
        budget = max(200, int(max_total_tris * len(g) / total))
        recs = (parts_in or {}).get(oid) or []
        solid = [r for r in recs if not r["ignored"] and r["count"] > 0]
        covered = bool(solid) and sum(r["count"] for r in solid) == len(g)
        parts_out: list[dict[str, Any]] = []
        if covered:
            chunks, running, decimated = [], 0, False
            for r in solid:
                seg = g[r["start"]:r["start"] + r["count"]]
                th, dec = _thin(seg, max(50, int(budget * r["count"] / len(g))))
                decimated = decimated or dec
                chunks.append(th)
                slo, shi = seg.reshape(-1, 3).min(axis=0), seg.reshape(-1, 3).max(axis=0)
                parts_out.append({"part_id": r["part_id"], "name": r["name"], "subtype": r["subtype"], "ignored": False, "triangles": int(r["count"]),
                                  "shown_start": running, "shown_count": int(len(th)), "size_mm": [round(float(x), 3) for x in (shi - slo)],
                                  "paint": {**summarise_paint(r["painted"]), "area": r.get("painted_area")}})
                running += len(th)
            thin = np.concatenate(chunks)
        else:
            thin, decimated = _thin(g, budget)
        for r in recs:
            if r["ignored"]:
                parts_out.append({"part_id": r["part_id"], "name": r["name"], "subtype": r["subtype"], "ignored": True, "triangles": 0,
                                  "shown_start": 0, "shown_count": 0, "size_mm": None, "paint": summarise_paint({})})
        lo, hi = g.reshape(-1, 3).min(axis=0), g.reshape(-1, 3).max(axis=0)
        merged: dict[str, int] = {}
        for r in solid:
            for code, n in r["painted"].items():
                merged[code] = merged.get(code, 0) + n
        paint_total = {**summarise_paint(merged), "area": merge_paint_area([r.get("painted_area") for r in solid])}
        out_objs.append({"object_id": oid, "name": name, "triangles": int(tri_count), "shown_triangles": int(len(thin)), "decimated": decimated,
                         "size_mm": [round(float(x), 3) for x in (hi - lo)], "parts": parts_out, "paint": paint_total, "tris_b64": encode_tris(thin),
                         "default_filament": int(((info or {}).get("object_extruder") or {}).get(oid) or 1)})
    if any(o["decimated"] for o in out_objs):
        warnings.append("large meshes are thinned for the viewer; the saved product uses the original file")
    painted = [o for o in out_objs if o["paint"]["triangles"]]
    for o in painted:
        ar = o["paint"].get("area")
        if ar and ar["total_mm2"] > 0:
            share = ", ".join(f"filament {k}: {100 * v / ar['total_mm2']:.0f}%" for k, v in ar["by_filament_mm2"].items())
            warnings.append(f"object {o['object_id']} painted surface area (rough guide, not material): {share}; "
                            f"{100 * ar['split_mm2'] / ar['total_mm2']:.0f}% is in subdivided triangles that are not decoded; "
                            f"{100 * ar['unpainted_mm2'] / ar['total_mm2']:.0f}% has no paint")
    if painted:
        warnings.append(f"this file has painted colours (per-triangle colour assignments on {len(painted)} object(s)). The viewer shows the painted colours it can decode; "
                        "subdivided paint regions are shown in the object's own default filament. The plate Forge generates for slicing carries the paint through "
                        "(unverified against a real slicer, DECISIONS D43)")
    return {"kind": kind, "objects": out_objs, "project": (info or {}).get("project") or {},
            "instances": [{"object_id": oid, "instance_id": iid, "plate": plate, "matrix": [round(float(x), 5) for x in m.reshape(-1)]}
                          for oid, iid, plate, m in placements],
            "plates": sorted({p for _o, _i, p, _m in placements}), "warnings": warnings}


def first_matrices(placements: list[tuple[Any, ...]]) -> dict[int, np.ndarray]:
    """The 4x4 placement of the first instance of each object (what the plate prints), from `load_objects`' placements."""
    out: dict[int, np.ndarray] = {}
    for pl in placements:
        out.setdefault(int(pl[0]), np.asarray(pl[3], dtype=np.float64).reshape(4, 4))
    return out


def uniform_scale(matrix: np.ndarray | None) -> float | None:
    """The scale a placement applies if it is the same on all three axes (within 1 %), else None. No matrix means 1."""
    if matrix is None:
        return 1.0
    lin = np.asarray(matrix, dtype=np.float64).reshape(4, 4)[:3, :3]
    norms = np.linalg.norm(lin, axis=0)
    if float(norms.min()) <= 0 or float(norms.max() / norms.min()) > 1.01:
        return None
    return float(norms.mean())


def printed_size(tris: np.ndarray, matrix: np.ndarray | None) -> np.ndarray:
    """Triangles as they are printed (the placement's rotation and scale applied; position does not matter for gaps and classes)."""
    if matrix is None:
        return np.asarray(tris, dtype=np.float64)
    lin = np.asarray(matrix, dtype=np.float64).reshape(4, 4)[:3, :3]
    out = np.asarray(tris, dtype=np.float64) @ lin.T
    return out[:, ::-1, :] if np.linalg.det(lin) < 0 else out


# --- full-detail meshes for the real viewer (D68) ---------------------------------------------------------------------------------------------
RENDER_CAP = 400_000          # triangles per mesh sent to the viewer; larger meshes are thinned (and then cannot be posed part by part)


def render_meshes(stream: BinaryIO, extension: str, size_bytes: int, object_ids: list[int]) -> list[dict[str, Any]]:
    """Un-thinned triangles of the listed objects for the WebGL viewer, plus one byte per triangle saying which file filament paints it:
    0 = unpainted (the object's own default filament), n = filament n (a simple paint code, D38), 255 = a subdivided paint region that is not decoded.
    [{object_id, tris (N,3,3) float32 in mm, fil (N,) uint8, parts [{part_id, start, count}], thinned}]"""
    parts: dict[int, list[dict[str, Any]]] = {}
    paint: dict[int, list[str | None]] = {}
    _kind, objs, _placements, _w = load_objects(stream, extension, size_bytes, parts_out=parts, paint_out=paint)
    out = []
    for oid in object_ids:
        if oid not in objs:
            continue
        _name, g, _n = objs[oid]
        codes = paint.get(oid)
        fil = np.zeros(len(g), dtype=np.uint8)
        if codes:
            for i, c in enumerate(codes):
                if c:
                    e = paint_extruder(c)
                    fil[i] = min(e, 254) if e else 255
        solid = [r for r in parts.get(oid, []) if not r["ignored"] and r["count"] > 0]
        covered = bool(solid) and sum(r["count"] for r in solid) == len(g)
        tris = np.ascontiguousarray(g, dtype=np.float32)
        thinned = False
        if len(tris) > RENDER_CAP:
            idx = np.linspace(0, len(tris) - 1, RENDER_CAP).astype(np.int64)
            tris, fil, thinned, covered = tris[idx], fil[idx], True, False
        out.append({"object_id": oid, "tris": tris, "fil": fil, "thinned": thinned,
                    "parts": [{"part_id": r["part_id"], "start": int(r["start"]), "count": int(r["count"])} for r in solid] if covered else []})
    return out


def pack_meshes(meshes: list[dict[str, Any]]) -> bytes:
    """FMSH | u32 header length | JSON header (padded to 4 bytes) | per mesh: float32 positions (N*9) then uint8 filament per triangle (padded to 4)."""
    import json
    import struct
    body = bytearray()
    heads = []
    for m in meshes:
        n = len(m["tris"])
        pos_off = len(body)
        body += np.ascontiguousarray(m["tris"], dtype="<f4").tobytes()
        col_off = len(body)
        body += m["fil"].tobytes()
        body += b"\0" * (-len(body) % 4)
        heads.append({"object_id": m["object_id"], "tris": n, "pos": pos_off, "col": col_off, "parts": m["parts"], "thinned": m["thinned"]})
    h = json.dumps({"meshes": heads}).encode()
    h += b" " * (-(8 + len(h)) % 4)
    return b"FMSH" + struct.pack("<I", len(h)) + h + bytes(body)
