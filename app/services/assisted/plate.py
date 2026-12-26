"""Build the slicing plate for a product (milestone 3, slice 2): the product's objects x their quantities, laid out on ONE bed, each tagged with
the extruder number of its colour slot, written as a new 3MF in Forge's own data folder.

Nothing here touches the owner's files: meshes are read from the original and baked into a new package.

What is and is not known about the output format (see DECISIONS D37): the 3MF core parts and the Bambu/Orca `Metadata/model_settings.config`
layout (object -> `name`, `extruder`; plate -> `model_instance`) follow what the plate reader in this project already parses. The `extruder`
metadata key and the `BambuStudio:3mfVersion` marker are written from knowledge of the Bambu/Orca format and have NOT been confirmed against a
real install. The slice step therefore cross-checks how many filament slots the slicer reported and warns when it differs.
"""
from __future__ import annotations

import hashlib
import io
import zipfile
from dataclasses import dataclass, field
from typing import Any
from xml.sax.saxutils import escape, quoteattr

import numpy as np

DEFAULT_BED_MM = (256.0, 256.0)     # used (and flagged) when the printer has no build volume saved
BED_MARGIN_MM = 10.0                # keep clear of the bed edge (skirt / brim / purge line live here)
GAP_MM = 5.0                        # space between neighbouring objects
NS_CORE = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
NS_PROD = "http://schemas.microsoft.com/3dmanufacturing/production/2015/06"


class PlateError(Exception):
    """The plate cannot be built (the message is shown to the user)."""


@dataclass
class PlateItem:
    object_id: int
    name: str
    extruder: int                       # 1-based colour-slot number
    triangles: np.ndarray               # (n,3,3) float64, object space: orientation applied, min z = 0, footprint centred on the origin
    width: float = 0.0
    depth: float = 0.0
    height: float = 0.0
    copies: int = 1
    negatives: list[tuple[str, np.ndarray]] = field(default_factory=list)   # (name, triangles) holes handed to the slicer, same frame as `triangles`
    paint: list[str | None] | None = None   # per-triangle Bambu/Orca `paint_color` codes (same order as `triangles`), written through verbatim


@dataclass
class Layout:
    placements: list[dict[str, Any]] = field(default_factory=list)   # {object_id, copy, x, y, width, depth, height}
    bed: tuple[float, float] = DEFAULT_BED_MM
    bed_assumed: bool = True
    warnings: list[str] = field(default_factory=list)


def orient_many(tris: np.ndarray, matrix: np.ndarray | None, extras: list[np.ndarray]) -> tuple[np.ndarray, list[np.ndarray]]:
    """`orient`, applying the very same rotation, winding fix and shift (computed from `tris` only) to each of `extras`."""
    def rot(a: np.ndarray) -> np.ndarray:
        t = np.asarray(a, dtype=np.float64)
        if matrix is not None:
            m = np.asarray(matrix, dtype=np.float64).reshape(4, 4)
            t = t @ m[:3, :3].T
            if np.linalg.det(m[:3, :3]) < 0:
                t = t[:, ::-1, :]
        return t
    t = rot(tris)
    flat = t.reshape(-1, 3)
    lo, hi = flat.min(axis=0), flat.max(axis=0)
    shift = np.array([-(lo[0] + hi[0]) / 2.0, -(lo[1] + hi[1]) / 2.0, -lo[2]])
    return t + shift, [rot(e) + shift for e in extras]


def orient(tris: np.ndarray, matrix: np.ndarray | None) -> np.ndarray:
    """Apply the rotation/scale of the object's placement in the original file (the owner's chosen print orientation), drop it onto z=0
    and centre its footprint on the origin. Translation of the original placement is dropped (the layout decides the position)."""
    t = np.asarray(tris, dtype=np.float64)
    if matrix is not None:
        m = np.asarray(matrix, dtype=np.float64).reshape(4, 4)
        t = t @ m[:3, :3].T
        if np.linalg.det(m[:3, :3]) < 0:        # a mirror turns the triangles inside out; restore the winding
            t = t[:, ::-1, :]
    flat = t.reshape(-1, 3)
    lo, hi = flat.min(axis=0), flat.max(axis=0)
    shift = np.array([-(lo[0] + hi[0]) / 2.0, -(lo[1] + hi[1]) / 2.0, -lo[2]])
    return t + shift


# --- print orientation of a piece (D51). "up" names the axis of the piece, as it sits on the plate after the file's own placement, that ends up pointing at the ceiling.
UPS = ("file", "auto", "z-", "x+", "x-", "y+", "y-")
_ROT = {"file": np.eye(3), "z-": np.diag([1.0, -1.0, -1.0]),
        "x+": np.array([[0.0, 0, -1], [0, 1, 0], [1, 0, 0]]), "x-": np.array([[0.0, 0, 1], [0, 1, 0], [-1, 0, 0]]),
        "y+": np.array([[1.0, 0, 0], [0, 0, -1], [0, 1, 0]]), "y-": np.array([[1.0, 0, 0], [0, 0, 1], [0, -1, 0]])}


def rotation_for_up(up: str) -> np.ndarray:
    """4x4 proper rotation (determinant +1) that turns the chosen axis to point up; "file" is the identity."""
    r = np.eye(4)
    r[:3, :3] = _ROT[up]
    return r


def overhang_area(tris: np.ndarray, limit_deg: float = 45.0) -> tuple[float, float]:
    """(overhang, bed contact) in mm2 for a piece lying on z = its minimum: downward-facing area steeper than `limit_deg` from vertical that is not on the bed, and the area on the bed."""
    t = np.asarray(tris, dtype=np.float64)
    n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    area = np.linalg.norm(n, axis=1) / 2.0
    nz = np.divide(n[:, 2], 2.0 * area, out=np.zeros(len(t)), where=area > 0)
    zmin = float(t[:, :, 2].min())
    on_bed = t[:, :, 2].max(axis=1) <= zmin + 0.05
    down = nz < -np.cos(np.radians(limit_deg))
    return float(area[down & ~on_bed].sum()), float(area[down & on_bed].sum())


def choose_up(tris: np.ndarray, matrix: np.ndarray | None) -> tuple[str, float, float]:
    """The axis-aligned way up with the least overhang (more bed contact breaks ties); a way with no bed contact at all is not chosen over one that has some."""
    base = orient_many(tris, matrix, [])[0]
    best: tuple[tuple[int, float, float], str, float, float] | None = None
    for up in ("file", "z-", "x+", "x-", "y+", "y-"):
        r = _ROT[up]
        over, contact = overhang_area(base @ r.T)
        key = (0 if contact > 0 else 1, round(over, 3), -contact)
        if best is None or key < best[0]:
            best = (key, up, over, contact)
    assert best is not None
    return best[1], best[2], best[3]


def is_mirror(matrix: np.ndarray | None) -> bool:
    return matrix is not None and float(np.linalg.det(np.asarray(matrix, dtype=np.float64).reshape(4, 4)[:3, :3])) < 0


def make_item(object_id: int, name: str, extruder: int, tris: np.ndarray, matrix: np.ndarray | None, copies: int,
              paint: list[str | None] | None = None, negatives: list[tuple[str, np.ndarray]] | None = None) -> PlateItem:
    if paint is not None and (len(paint) != len(tris) or is_mirror(matrix)):
        paint = None            # a mirror reverses the vertex order of every triangle, which would make split codes point at the wrong corners
    o, neg = orient_many(tris, matrix, [n for _nm, n in (negatives or [])])
    flat = o.reshape(-1, 3)
    size = flat.max(axis=0) - flat.min(axis=0)
    return PlateItem(object_id=object_id, name=name, extruder=extruder, triangles=o, width=float(size[0]), depth=float(size[1]),
                     height=float(size[2]), copies=copies, paint=paint,
                     negatives=[(nm, t) for (nm, _o), t in zip(negatives or [], neg)])


def layout(items: list[PlateItem], bed: tuple[float, float] | None, bed_z: float | None, gap: float = GAP_MM, margin: float = BED_MARGIN_MM) -> Layout:
    """Shelf packing of the footprints (copies included) on one bed. Raises PlateError if it does not fit; Forge builds a single plate."""
    out = Layout(bed=bed or DEFAULT_BED_MM, bed_assumed=bed is None)
    if bed is None:
        out.warnings.append(f"the printer has no build volume saved; assumed a {DEFAULT_BED_MM[0]:g} x {DEFAULT_BED_MM[1]:g} mm bed")
    ux, uy = out.bed[0] - 2 * margin, out.bed[1] - 2 * margin
    if ux <= 0 or uy <= 0:
        raise PlateError("the bed is smaller than the safety margin")
    boxes = [(it, c) for it in items for c in range(it.copies)]
    for it in items:
        if bed_z is not None and it.height > bed_z:
            raise PlateError(f"'{it.name}' is {it.height:.1f} mm tall in its file orientation but the printer's build height is {bed_z:g} mm")
        if min(it.width, it.depth) > min(ux, uy) or max(it.width, it.depth) > max(ux, uy):
            raise PlateError(f"'{it.name}' ({it.width:.1f} x {it.depth:.1f} mm) does not fit the {out.bed[0]:g} x {out.bed[1]:g} mm bed "
                             f"(usable {ux:g} x {uy:g} mm after the {margin:g} mm margin)")
    boxes.sort(key=lambda b: (-b[0].depth, -b[0].width, b[0].object_id, b[1]))
    x = y = row_h = 0.0
    for it, c in boxes:
        if x > 0 and x + it.width > ux:             # next shelf
            x, y, row_h = 0.0, y + row_h + gap, 0.0
        if y + it.depth > uy:
            raise PlateError(f"the product's objects do not fit on one {out.bed[0]:g} x {out.bed[1]:g} mm plate "
                             f"({sum(i.copies for i in items)} pieces). Lower a quantity or leave an object out of this slice")
        out.placements.append({"object_id": it.object_id, "copy": c, "x": round(margin + x + it.width / 2, 3),
                               "y": round(margin + y + it.depth / 2, 3), "width": round(it.width, 3), "depth": round(it.depth, 3),
                               "height": round(it.height, 3)})
        x += it.width + gap
        row_h = max(row_h, it.depth)
    return out


def _mesh_xml(tris: np.ndarray, paint: list[str | None] | None = None) -> str:
    pts = np.round(tris.reshape(-1, 3), 5)
    uniq, inv = np.unique(pts, axis=0, return_inverse=True)
    idx = inv.reshape(-1, 3)
    keep = (idx[:, 0] != idx[:, 1]) & (idx[:, 1] != idx[:, 2]) & (idx[:, 0] != idx[:, 2])     # drop collapsed triangles
    v = "".join(f'<vertex x="{a:.5f}" y="{b:.5f}" z="{c:.5f}"/>' for a, b, c in uniq)
    if paint is None:
        t = "".join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in idx[keep])
    else:
        # vertex order of every triangle is kept exactly (np.unique only renumbers vertices), because split paint codes are defined against it
        codes = [paint[i] for i in np.flatnonzero(keep)]
        t = "".join(f'<triangle v1="{a}" v2="{b}" v3="{c}"' + (f' paint_color="{p}"' if p else "") + "/>" for (a, b, c), p in zip(idx[keep], codes))
    return f"<mesh><vertices>{v}</vertices><triangles>{t}</triangles></mesh>"


def write_3mf(items: list[PlateItem], lay: Layout, title: str, project_settings: bytes | None = None) -> bytes:
    """The package bytes. Object ids are 1..n in item order (not the original file's ids); `source_object_id` is kept in the object name."""
    ids = {it.object_id: i + 1 for i, it in enumerate(items)}
    objs, build, cfg_objs, cfg_inst = [], [], [], []
    sub_files: dict[str, str] = {}          # items with holes use the component layout seen in a real Bambu Studio project (D49)
    for it in items:
        oid = ids[it.object_id]
        if not it.negatives:
            objs.append(f'<object id="{oid}" type="model" name={quoteattr(it.name)}>{_mesh_xml(it.triangles, it.paint)}</object>')
            cfg_objs.append(f'<object id="{oid}"><metadata key="name" value={quoteattr(it.name)}/>'
                            f'<metadata key="extruder" value="{it.extruder}"/><part id="{oid}" subtype="normal_part"/></object>')
            continue
        path = f"3D/Objects/object_{oid}.model"
        base = 1000 * oid
        subs = [(base + 1, "normal_part", it.name, it.triangles, it.paint)] + [(base + 2 + k, "negative_part", nm, t, None) for k, (nm, t) in enumerate(it.negatives)]
        sub_files[path] = (f'<?xml version="1.0" encoding="UTF-8"?><model unit="millimeter" xml:lang="en-US" xmlns="{NS_CORE}" xmlns:p="{NS_PROD}" '
                           f'requiredextensions="p"><metadata name="BambuStudio:3mfVersion">1</metadata><resources>'
                           + "".join(f'<object id="{sid}" type="other">{_mesh_xml(t, pt)}</object>' for sid, _st, _nm, t, pt in subs) + '</resources></model>')
        comps = "".join(f'<component p:path="/{path}" objectid="{sid}"/>' for sid, *_ in subs)
        objs.append(f'<object id="{oid}" type="model" name={quoteattr(it.name)}><components>{comps}</components></object>')
        parts = "".join(f'<part id="{sid}" subtype="{st}"><metadata key="name" value={quoteattr(nm)}/>'
                        + (f'<metadata key="extruder" value="{it.extruder}"/>' if st == "normal_part" else "") + "</part>" for sid, st, nm, _t, _p in subs)
        cfg_objs.append(f'<object id="{oid}"><metadata key="name" value={quoteattr(it.name)}/><metadata key="extruder" value="{it.extruder}"/>{parts}</object>')
    for p in lay.placements:
        oid = ids[p["object_id"]]
        build.append(f'<item objectid="{oid}" transform="1 0 0 0 1 0 0 0 1 {p["x"]} {p["y"]} 0"/>')
        cfg_inst.append(f'<model_instance><metadata key="object_id" value="{oid}"/><metadata key="instance_id" value="{p["copy"]}"/></model_instance>')
    prod = f' xmlns:p="{NS_PROD}" requiredextensions="p"' if sub_files else ""
    model = (f'<?xml version="1.0" encoding="UTF-8"?><model unit="millimeter" xml:lang="en-US" xmlns="{NS_CORE}"{prod}>'
             f'<metadata name="Title">{escape(title)}</metadata><metadata name="Application">Forge (assisted slice plate)</metadata>'
             f'<metadata name="BambuStudio:3mfVersion">1</metadata>'
             f'<resources>{"".join(objs)}</resources><build>{"".join(build)}</build></model>')
    config = ('<?xml version="1.0" encoding="UTF-8"?><config>' + "".join(cfg_objs) +
              '<plate><metadata key="plater_id" value="1"/>' + "".join(cfg_inst) + "</plate></config>")
    content_types = ('<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                     '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                     '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>'
                     '<Default Extension="config" ContentType="text/xml"/></Types>')
    rels = ('<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Target="/3D/3dmodel.model" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", content_types)
        z.writestr("_rels/.rels", rels)
        z.writestr("3D/3dmodel.model", model)
        for pth, xml in sub_files.items():
            z.writestr(pth, xml)
        if sub_files:
            z.writestr("3D/_rels/3dmodel.model.rels", '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                       + "".join(f'<Relationship Target="/{pth}" Id="rel-{i + 1}" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>'
                                 for i, pth in enumerate(sub_files)) + "</Relationships>")
        z.writestr("Metadata/model_settings.config", config)
        if project_settings:
            # the print / printer / filament settings the owner saved in the original file; a profile chosen in Forge still overrides them
            z.writestr("Metadata/project_settings.config", project_settings)
    return buf.getvalue()


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()