"""Connect the best-fitting ball-and-socket pair on one plate of a Bambu/Orca 3MF.

Use as a module:

    from connect_joints import connect_joints

    # Analyse only (nothing written) - returns the result dict
    info = connect_joints("dog.3mf", plate=1, include_pivot=True)

    # You choose what is what (nothing is guessed): ids that must stay put, ids that move together.
    # "6" = the whole object 6, "4/2" = part 2 inside object 4.
    info = connect_joints("dog.3mf", plate=1, body_ids=["6"], appendage_ids=["20"])

    # Write an assembled 3MF, with the interactive preview, and also get the dict
    info = connect_joints("dog.3mf", "dog_connected.3mf", plate=2,
                          preview=True, preview_html="preview.html", return_result=True)

Result (None if no ball/socket pair was found):

    {"body":      <object id of the piece that stays put>,
     "appendage": {"id": <object id of the piece that moved>,
                   "relative_position": [x, y, z, rx, ry, rz]},      # euler, see below
     "moved_with": [{"id", "relative_position"}, ...]                # only if >1 appendage id
     "joint":     {"pivot": [x, y, z], "axis": [x, y, z]}}            # only if include_pivot

"body" / "appendage" are the two pieces that actually hold the ball and socket;
every other appendage id is moved by the same rigid transform and listed in "moved_with".

Everything is expressed in the BODY object's frame: its origin is (0, 0, 0), its
axes are the body's own axes (rotation of its build item), and units are real
plate millimetres (scale is stripped, so a 1.25x scaled body still reports mm).
Rotation is extrinsic XYZ euler in degrees ([rx, ry, rz]); pass
rotation_format="quaternion" for [x, y, z, qx, qy, qz, qw] instead.
"pivot" is the ball joint's centre and "axis" the unit vector it spins about
(perpendicular to the neck plane, pointing out of the stalk towards the ball).

Pipeline:
  1. Strip the package down to the chosen plate (objects, build items, other
     plates' settings/thumbnails, unreferenced mesh files).
  2. Collapse identical copies on that plate down to one of each object.
  3. Detect balls and sockets on every object.
  4. Pick the single best (ball, socket) pair that sits on DIFFERENT objects.
  5. Find the flat face beside each joint, tilt the smaller object so its flat face
     lies flush on the other's, slide it so ball and socket line up sideways, then
     spin it about the neck axis so both pieces face the same way. Only that
     object's build-item transform is edited; mesh files are never rewritten, so
     paint/colour data survives untouched.

CLI: python connect_joints.py -h
"""
import argparse
import json
import logging
import re
import sys
import zipfile
import xml.etree.ElementTree as ET

import numpy as np
import trimesh
from scipy.optimize import least_squares
from scipy.spatial import cKDTree
from scipy.spatial.transform import Rotation

log = logging.getLogger("forge.connect_joints")
_say = log.info          # the script printed its progress; Forge logs it instead (the CLI below still shows it)

CORE_NS = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
PROD_NS = "http://schemas.microsoft.com/3dmanufacturing/production/2015/06"
MODEL_PATH = "3D/3dmodel.model"
RELS_PATH = "3D/_rels/3dmodel.model.rels"
CONFIG_PATH = "Metadata/model_settings.config"
PLATE_FILE = re.compile(r"^Metadata/(?:plate|plate_no_light|top|pick)_(\d+)(?:_small)?\.(?:png|json)$")


def _core(tag):
    return f"{{{CORE_NS}}}{tag}"


# --------------------------------------------------------------------------
# 3MF package helpers
# --------------------------------------------------------------------------
def read_package(path):
    with zipfile.ZipFile(path, "r") as z:
        return {info.filename: z.read(info.filename) for info in z.infolist()}


def write_package(files, path):
    names = sorted(files, key=lambda n: (n != "[Content_Types].xml", n != "_rels/.rels"))
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name in names:
            z.writestr(name, files[name])


def parse_3mf_transform(transform_str):
    """3MF 'm00 m01 m02 m10 .. m22 tx ty tz' (row vectors) -> 4x4 column-vector matrix."""
    mat = np.eye(4)
    if not transform_str:
        return mat
    vals = [float(x) for x in transform_str.strip().split()]
    mat[:3, 0] = vals[0:3]
    mat[:3, 1] = vals[3:6]
    mat[:3, 2] = vals[6:9]
    mat[:3, 3] = vals[9:12]
    return mat


def format_3mf_transform(mat):
    vals = np.concatenate([mat[:3, 0], mat[:3, 1], mat[:3, 2], mat[:3, 3]])
    return " ".join(f"{v:.9g}" for v in vals)


# --------------------------------------------------------------------------
# Step 1: strip to the chosen plate
# --------------------------------------------------------------------------
def get_plate_object_ids(files, plate):
    """Object IDs placed on the given plate according to Metadata/model_settings.config."""
    if CONFIG_PATH not in files:
        return None  # not a Bambu/Orca multi-plate 3MF
    root = ET.fromstring(files[CONFIG_PATH])
    for node in root.findall("plate"):
        meta = {m.get("key"): m.get("value") for m in node.findall("metadata")}
        if meta.get("plater_id") == str(plate):
            return {
                m.get("value")
                for inst in node.findall("model_instance")
                for m in inst.findall("metadata")
                if m.get("key") == "object_id"
            }
    return None


def drop_objects(files, drop_ids):
    """Remove top-level objects from the model, the slicer config and the package.

    Text-level edits only, so namespaces/prefixes/attribute order stay exactly as
    the slicer wrote them. Mesh files that nothing references afterwards are
    deleted together with their relationship entries.
    """
    model = files[MODEL_PATH].decode("utf-8")
    config = files[CONFIG_PATH].decode("utf-8") if CONFIG_PATH in files else None

    for oid in drop_ids:
        q = re.escape(oid)
        model = re.sub(rf'[ \t]*<item objectid="{q}"[^>]*/>[ \t]*\n?', "", model)
        model = re.sub(rf'[ \t]*<object id="{q}"[^>]*>.*?</object>[ \t]*\n?', "", model, flags=re.S)
        if config is not None:
            config = re.sub(rf'[ \t]*<object id="{q}">.*?</object>[ \t]*\n?', "", config, flags=re.S)
            config = re.sub(
                rf'[ \t]*<model_instance>\s*<metadata key="object_id" value="{q}"/>.*?</model_instance>[ \t]*\n?',
                "", config, flags=re.S)
            config = re.sub(rf'[ \t]*<assemble_item object_id="{q}"[^>]*/>[ \t]*\n?', "", config)

    files[MODEL_PATH] = model.encode("utf-8")
    if config is not None:
        files[CONFIG_PATH] = config.encode("utf-8")

    # Mesh files no remaining object points at are dead weight: delete them + their rels.
    root = ET.fromstring(files[MODEL_PATH])
    referenced = {
        c.get(f"{{{PROD_NS}}}path").lstrip("/")
        for c in root.iter(_core("component"))
        if c.get(f"{{{PROD_NS}}}path")
    }
    dead = {
        n for n in files
        if n.startswith("3D/") and n.endswith(".model") and n != MODEL_PATH and n not in referenced
    }
    for n in dead:
        del files[n]
    if RELS_PATH in files and dead:
        rels = files[RELS_PATH].decode("utf-8")

        def keep_rel(m):
            return "" if m.group(1).lstrip("/") in dead else m.group(0)

        rels = re.sub(r'[ \t]*<Relationship [^>]*Target="([^"]*)"[^>]*/>[ \t]*\n?', keep_rel, rels)
        files[RELS_PATH] = rels.encode("utf-8")
    return files


def strip_to_plate(files, plate=1):
    """Keep ONLY the chosen plate. This is the very first thing the script does."""
    plate_ids = get_plate_object_ids(files, plate)
    if plate_ids is None:
        if CONFIG_PATH in files:
            raise ValueError(f"Plate {plate} not found in this 3MF.")
        _say(f"No multi-plate metadata found - treating the whole file as plate {plate}.")
        return files

    root = ET.fromstring(files[MODEL_PATH])
    all_ids = {o.get("id") for o in root.iter(_core("object"))}
    drop_ids = sorted(all_ids - plate_ids, key=int)
    n_items_before = len(list(root.iter(_core("item"))))

    drop_objects(files, drop_ids)

    # Other plates' config blocks and thumbnails
    if CONFIG_PATH in files:
        config = files[CONFIG_PATH].decode("utf-8")

        def keep_plate(m):
            pid = re.search(r'key="plater_id" value="(\d+)"', m.group(0))
            return m.group(0) if (pid and pid.group(1) == str(plate)) else ""

        config = re.sub(r"[ \t]*<plate>.*?</plate>[ \t]*\n?", keep_plate, config, flags=re.S)
        files[CONFIG_PATH] = config.encode("utf-8")
    for name in list(files):
        m = PLATE_FILE.match(name)
        if m and m.group(1) != str(plate):
            del files[name]

    root = ET.fromstring(files[MODEL_PATH])
    n_items_after = len(list(root.iter(_core("item"))))
    _say(f"Stripped to plate {plate}: {n_items_after} of {n_items_before} build items kept, "
          f"{len(drop_ids)} object(s) from other plates removed.")
    return files


# --------------------------------------------------------------------------
# Step 2: read the plate geometry straight from the model XML
# --------------------------------------------------------------------------
def decode_paint_state(code):
    """Dominant filament of one triangle's Bambu/Orca 'paint_color' value (0 = unpainted).

    The value is a triangle-split tree written as hex nibbles, last character first.
    A leaf nibble holds the state in its top two bits (3 means 'read one more nibble
    and add it to 3'); the low two bits say how many children a split node has.
    """
    try:
        nib = [int(c, 16) for c in reversed(code)]
        pos, counts = 0, {}

        def walk(weight):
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
        return max(counts, key=counts.get)
    except (ValueError, IndexError):
        return 0


def get_filament_colours(files):
    try:
        cols = json.loads(files["Metadata/project_settings.config"].decode("utf-8"))["filament_colour"]
        return [tuple(int(c.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4)) for c in cols]
    except (KeyError, ValueError, TypeError):
        return []


def get_object_extruders(files):
    out = {}
    if CONFIG_PATH in files:
        for obj in ET.fromstring(files[CONFIG_PATH]).findall("object"):
            for m in obj.findall("metadata"):
                if m.get("key") == "extruder":
                    out[obj.get("id")] = int(m.get("value"))
    return out


def face_colours(files, obj):
    """(n_faces, 3) uint8 painted colour per face of obj['world'], or None if unknown."""
    palette = get_filament_colours(files)
    if not palette:
        return None
    default = get_object_extruders(files).get(obj["object_id"], 1)
    lut = np.array([palette[min(default, len(palette)) - 1]] + palette, dtype=np.uint8)
    return lut[np.clip(obj["face_states"], 0, len(lut) - 1)]


def _read_mesh_objects(model_bytes):
    """{object_id: (trimesh.Trimesh, per-face paint state)} for every object that carries a mesh."""
    out = {}
    for obj in ET.fromstring(model_bytes).iter(_core("object")):
        mesh = obj.find(_core("mesh"))
        if mesh is None:
            continue
        v = np.array([[float(x.get("x")), float(x.get("y")), float(x.get("z"))]
                      for x in mesh.iter(_core("vertex"))])
        tris = list(mesh.iter(_core("triangle")))
        f = np.array([[int(x.get("v1")), int(x.get("v2")), int(x.get("v3"))] for x in tris])
        codes = {}
        states = np.array([codes.setdefault(c, decode_paint_state(c)) if (c := x.get("paint_color")) else 0
                           for x in tris], dtype=np.int32)
        out[obj.get("id")] = (trimesh.Trimesh(v, f, process=False), states)
    return out


def load_plate_objects(files):
    """One entry per build item: its transform, its parts and its world-space mesh.

    Resolved from the XML (item -> object -> components -> mesh), never from
    trimesh's scene-graph order, so item/plate bookkeeping can't drift.
    """
    root = ET.fromstring(files[MODEL_PATH])
    objects = {o.get("id"): o for o in root.iter(_core("object"))}
    root_meshes = None
    file_cache = {}

    def mesh_for(path, obj_id):
        nonlocal root_meshes
        if path:
            name = path.lstrip("/")
            if name not in file_cache:
                file_cache[name] = _read_mesh_objects(files[name])
            return file_cache[name][obj_id]
        if root_meshes is None:
            root_meshes = _read_mesh_objects(files[MODEL_PATH])
        return root_meshes[obj_id]

    result = []
    for item in root.iter(_core("item")):
        oid = item.get("objectid")
        item_T = parse_3mf_transform(item.get("transform"))
        obj = objects[oid]
        comps = list(obj.iter(_core("component")))
        parts, part_states = [], []
        if comps:
            for c in comps:
                local, st = mesh_for(c.get(f"{{{PROD_NS}}}path"), c.get("objectid"))
                parts.append((local, parse_3mf_transform(c.get("transform"))))
                part_states.append(st)
        else:
            local, st = mesh_for(None, oid)
            parts.append((local, np.eye(4)))
            part_states.append(st)

        world_parts = []
        for local, comp_T in parts:
            m = local.copy()
            m.apply_transform(item_T @ comp_T)
            world_parts.append(m)
        world = trimesh.util.concatenate(world_parts) if len(world_parts) > 1 else world_parts[0]

        fingerprint = tuple(
            (len(l.vertices), len(l.faces), tuple(np.round(l.extents, 2))) for l, _ in parts
        )
        result.append({
            "object_id": oid,
            "item_T": item_T,
            "parts": parts,
            "part_ids": [c.get("objectid") for c in comps] if comps else [None],
            "part_worlds": world_parts,                  # one world-space mesh per part
            "world": world,
            "face_states": np.concatenate(part_states),   # same face order as 'world'
            "fingerprint": fingerprint,
        })
    return result


def dedupe_plate_objects(files, objs):
    """Identical copies on the plate (same geometry) collapse to the first one."""
    seen, keep, drop = set(), [], []
    for o in objs:
        if o["fingerprint"] in seen:
            drop.append(o["object_id"])
        else:
            seen.add(o["fingerprint"])
            keep.append(o)
    if drop:
        drop_objects(files, drop)
        _say(f"Skipped {len(drop)} duplicate cop{'y' if len(drop) == 1 else 'ies'} on the plate "
              f"(object IDs {', '.join(drop)}).")
    return keep


# --------------------------------------------------------------------------
# Step 3: ball / socket detection
# --------------------------------------------------------------------------
def fit_sphere(points):
    """Fits a sphere to a 3D point cloud using least squares."""
    def residuals(params, pts):
        return np.linalg.norm(pts - params[:3], axis=1) - params[3]

    center_guess = np.mean(points, axis=0)
    radius_guess = np.mean(np.linalg.norm(points - center_guess, axis=1))
    result = least_squares(residuals, np.append(center_guess, radius_guess),
                           args=(points,), max_nfev=100)
    return result.x[:3], result.x[3], float(np.sqrt(np.mean(result.fun ** 2)))


def detect_joints(mesh, min_radius=2.5, max_radius=12.0, rmse_thresh=0.12,
                  min_pts=100, min_coverage=0.05, max_samples=40000):
    """Finds true spherical balls (convex) and sockets (concave) on one piece.

    Every surface vertex votes for where a sphere of radius R would have to be
    centred, using its normal (behind the surface for a ball, in front of it for
    a socket). A genuine joint makes thousands of vertices agree on one centre
    and radius; cylinders, ridges and organic bumps do not, so they drop out.
    """
    if len(mesh.faces) < 200:
        return []
    mesh.fix_normals()
    verts = np.asarray(mesh.vertices)
    norms = np.asarray(mesh.vertex_normals)
    if len(verts) > max_samples:
        idx = np.linspace(0, len(verts) - 1, max_samples).astype(int)
        verts, norms = verts[idx], norms[idx]

    voxel = 0.75
    min_votes = 40
    joints = []
    for kind, sign in (("ball", -1.0), ("socket", 1.0)):
        cands = []
        for R in np.arange(min_radius, max_radius + 1e-6, 0.3):
            centres = verts + sign * R * norms
            keys = np.floor(centres / voxel).astype(np.int64)
            keys -= keys.min(axis=0)
            span = keys.max(axis=0) + 1
            flat = (keys[:, 0] * span[1] + keys[:, 1]) * span[2] + keys[:, 2]
            uniq, inv, cnt = np.unique(flat, return_inverse=True, return_counts=True)
            for ui in np.nonzero(cnt >= min_votes)[0]:
                cands.append((cnt[ui], R, centres[inv == ui].mean(axis=0)))
        cands.sort(key=lambda c: -c[0])

        found = []
        for _, R, c in cands[:300]:
            d = np.linalg.norm(verts - c, axis=1)
            near = np.abs(d - R) < 0.6
            if near.sum() < min_pts:
                continue
            dirs = (verts[near] - c) / d[near, None]
            facing = np.sum(dirs * norms[near], axis=1) * (1.0 if kind == "ball" else -1.0)
            ok = facing > 0.9
            if ok.sum() < min_pts:
                continue
            centre, r, rmse = fit_sphere(verts[near][ok])
            coverage = float(np.linalg.eigvalsh(np.cov(dirs[ok].T))[0])  # ~0 for cylinders/arcs
            if not (min_radius <= r <= max_radius) or rmse > rmse_thresh or coverage < min_coverage:
                continue
            if any(np.linalg.norm(centre - f["center"]) < 1.0 and abs(r - f["radius"]) < 0.8 for f in found):
                continue
            found.append({"type": kind, "center": centre, "radius": r, "rmse": rmse,
                          "num_pts": int(ok.sum()), "coverage": coverage})
        joints.extend(found)
    return joints


def find_mating_plane(mesh, joint, angle_tol_deg=3.0, offset_tol=0.25):
    """The flat face a joint seats against, on the same piece as the joint.

    For a ball this is the flat shoulder at the end of its stalk (the ball
    stands proud of it); for a socket it is the flat rim/bottom the socket opens
    through (the socket centre lies behind it). Returned as outward normal n and
    offset d (n.x = d), or None if the piece has no suitable planar face.
    """
    centre, radius, kind = joint["center"], joint["radius"], joint["type"]
    fn, area, fc = mesh.face_normals, mesh.area_faces, mesh.triangles_center
    near = np.linalg.norm(fc - centre, axis=1) < 3.0 * radius
    fn, area, fc = fn[near], area[near], fc[near]
    if len(fn) == 0:
        return None

    cos_tol = np.cos(np.radians(angle_tol_deg))
    _, first, inv = np.unique(np.round(fn / 0.05).astype(int), axis=0,
                              return_index=True, return_inverse=True)
    inv = inv.ravel()
    bin_area = np.bincount(inv, weights=area)

    best = None
    for b in np.argsort(-bin_area)[:12]:                    # most prominent face directions
        sel = inv == b
        n0 = (fn[sel] * area[sel, None]).sum(axis=0)
        n0 /= np.linalg.norm(n0)
        aligned = fn @ n0 > cos_tol
        off, a = fc[aligned] @ n0, area[aligned]
        if len(off) == 0:
            continue
        # strongest coplanar layer along n0 (parallel planes at other offsets are separate)
        edges = np.arange(off.min() - 0.1, off.max() + 0.2, 0.1)
        hist = np.convolve(np.histogram(off, edges, weights=a)[0], np.ones(5), mode="same")
        for _ in range(3):
            pk = int(np.argmax(hist))
            if hist[pk] <= 0:
                break
            d0 = 0.5 * (edges[pk] + edges[pk + 1])
            hist[max(0, pk - 5):pk + 6] = 0                  # suppress this layer, try the next
            layer = aligned.copy()
            layer[aligned] = np.abs(off - d0) < offset_tol
            if not layer.any():
                continue
            layer_area = float(area[layer].sum())
            n = (fn[layer] * area[layer, None]).sum(axis=0)
            n /= np.linalg.norm(n)
            d = float(np.average(fc[layer] @ n, weights=area[layer]))
            sd = float(centre @ n - d)                       # + : centre in front of the face
            sd = sd if kind == "ball" else -sd               # ball: in front; socket: behind
            if layer_area < 0.3 * np.pi * radius ** 2 or not (-0.25 * radius <= sd <= 1.6 * radius):
                continue
            if best is None or layer_area > best["area"]:
                best = {"n": n, "d": d, "area": layer_area, "depth": sd}
    return best


def seat_transform(moving, fixed):
    """4x4 world transform for the moving object so its flat face lies flush on the fixed one.

    Tilts the moving object (about its joint centre, shortest rotation) until its
    face points exactly against the fixed face, then slides it so the two faces
    are coplanar and the ball and socket line up sideways.
    """
    n_m, n_f = moving["plane"]["n"], fixed["plane"]["n"]
    pivot = moving["center"]
    R = trimesh.geometry.align_vectors(n_m, -n_f)
    to_pivot = np.eye(4)
    to_pivot[:3, 3] = pivot
    from_pivot = np.eye(4)
    from_pivot[:3, 3] = -pivot
    rot = to_pivot @ R @ from_pivot

    n_m2 = R[:3, :3] @ n_m
    d_m2 = float(n_m2 @ (rot @ np.append(n_m * moving["plane"]["d"], 1.0))[:3])
    between = fixed["center"] - pivot
    t = between - (between @ n_f) * n_f + (fixed["plane"]["d"] + d_m2) * n_f
    shift = np.eye(4)
    shift[:3, 3] = t
    return shift @ rot


def facing_vector(obj_mesh, joint):
    """Which way a piece 'looks', as a world-space vector (before any move).

    3MF stores no explicit facing - only one combined rotation/scale/translation
    matrix per object - so facing is read off the geometry (already in world space
    via those matrices): for the piece holding the SOCKET (the head) it points from
    the neck joint towards the middle of the piece; for the piece holding the BALL
    (the body) it points from the middle of the piece out to the neck joint.
    """
    mid = np.asarray(obj_mesh.vertices).mean(axis=0)
    return (mid - joint["center"]) if joint["type"] == "socket" else (joint["center"] - mid)


LIMB_MODES = ("auto", "outward", "down")


def limb_target(body_mesh, body_up, joint_center, mode="auto"):
    """The direction the moved piece's limb should point once seated, as a world-space vector, and why (D91).

    'outward' = away from the middle of the body, through the joint: right for a head or a tail. 'down' = along the body's own down (its model's
    -Z): right for a leg, which hangs from a joint low on the body rather than pointing away from the body's middle (that guess laid legs at
    90 degrees to where they belong). 'auto' picks 'down' when the joint sits in the lower part of the body (more than 15% of the body's height below
    its middle) and a way up is known, else 'outward'."""
    verts = np.asarray(body_mesh.vertices)
    outward = np.asarray(joint_center, float) - verts.mean(axis=0)
    if mode == "outward" or body_up is None:
        return outward, "away from the body's middle" + (" (the body's up is unknown)" if mode != "outward" else "")
    up = np.asarray(body_up, float)
    up = up / (np.linalg.norm(up) or 1.0)
    height = float(np.ptp(verts @ up)) or 1.0
    if mode == "down" or float(outward @ up) < -0.15 * height:
        return -up, "down (the joint is low on the body)" if mode != "down" else "down"
    return outward, "away from the body's middle"


def spin_about_axis(point, axis, angle):
    """4x4 rotation of `angle` radians about the line through `point` along `axis`."""
    axis = axis / np.linalg.norm(axis)
    K = np.array([[0, -axis[2], axis[1]], [axis[2], 0, -axis[0]], [-axis[1], axis[0], 0]])
    R = np.eye(3) + np.sin(angle) * K + (1 - np.cos(angle)) * (K @ K)
    T = np.eye(4)
    T[:3, :3] = R
    T[:3, 3] = point - R @ point
    return T


def facing_spin(M, moving, fixed, face_moving, face_fixed):
    """Extra spin (about the neck axis) so the moved piece faces the same way as the fixed one.

    Returns (4x4 matrix to apply after M, signed angle in degrees). Both facings are
    flattened into the plane the pieces meet in, so only the twist about the neck
    axis is corrected - the flush seating from seat_transform is not disturbed.
    """
    n = fixed["plane"]["n"]
    fm = M[:3, :3] @ face_moving
    ff = face_fixed
    a, b = fm - (fm @ n) * n, ff - (ff @ n) * n
    if np.linalg.norm(a) < 1e-6 or np.linalg.norm(b) < 1e-6:
        return np.eye(4), 0.0            # facing is along the neck axis: nothing to match
    ang = float(np.arctan2(n @ np.cross(a, b), a @ b))
    return spin_about_axis(fixed["center"], n, ang), float(np.degrees(ang))


# --------------------------------------------------------------------------
# Preview
# --------------------------------------------------------------------------
def _shrink(mesh, colours=None, face_count=60000):
    """Reduce a dense mesh for the browser; face colours follow via nearest original face."""
    if len(mesh.faces) <= face_count:
        return mesh, colours
    small = None
    try:
        small = mesh.simplify_quadric_decimation(face_count=face_count)
    except Exception:
        pass  # needs the optional 'fast-simplification' package
    if small is None:
        step = float(mesh.extents.max()) / 250.0
        while True:
            q = np.round(mesh.vertices / step).astype(np.int64)
            _, first, inv = np.unique(q, axis=0, return_index=True, return_inverse=True)
            faces = inv.ravel()[mesh.faces]
            faces = faces[(faces[:, 0] != faces[:, 1]) & (faces[:, 1] != faces[:, 2]) & (faces[:, 0] != faces[:, 2])]
            if len(faces) <= face_count:
                small = trimesh.Trimesh(mesh.vertices[first], faces, process=False)
                break
            step *= 1.2
    if colours is not None:
        _, nearest = cKDTree(mesh.triangles_center).query(small.triangles_center)
        colours = colours[nearest]
    return small, colours


def show_browser_before_after(before, after, html_path=None):
    import plotly.graph_objects as go                  # optional dependency, only needed for the preview page
    """Interactive 3D comparison, painted colours kept. `before`/`after`: lists of (mesh, colours|None)."""
    def merge(items):
        meshes = [m for m, _ in items]
        cols = [c if c is not None else np.full((len(m.faces), 3), 180, np.uint8) for m, c in items]
        return _shrink(trimesh.util.concatenate(meshes), np.concatenate(cols))
    (b_mesh, b_col), (a_mesh, a_col) = merge(before), merge(after)
    centre = b_mesh.centroid.copy()
    b_mesh.apply_translation(-centre)
    a_mesh.apply_translation(-centre)
    gap = max(b_mesh.extents[0], a_mesh.extents[0]) * 1.35
    b_mesh.apply_translation([-gap / 2.0, 0, 0])
    a_mesh.apply_translation([gap / 2.0, 0, 0])

    def mesh3d(m, cols, name):
        return go.Mesh3d(x=m.vertices[:, 0], y=m.vertices[:, 1], z=m.vertices[:, 2],
                         i=m.faces[:, 0], j=m.faces[:, 1], k=m.faces[:, 2],
                         facecolor=[f"rgb({r},{g},{b})" for r, g, b in cols],
                         opacity=1.0, name=name, flatshading=False)

    fig = go.Figure(data=[mesh3d(b_mesh, b_col, "Before (chosen plate)"), mesh3d(a_mesh, a_col, "After (Connected)")])
    fig.update_layout(title="3D Joint Assembly: Before (Left) vs. After (Right) - painted colours shown",
                      scene=dict(aspectmode="data"), margin=dict(l=0, r=0, b=0, t=40))
    if html_path:
        fig.write_html(html_path)
        _say(f"Wrote interactive preview to {html_path}")
    else:
        _say("\nOpening interactive 3D comparison in your web browser...")
        fig.show()


# --------------------------------------------------------------------------
# Main pipeline
# --------------------------------------------------------------------------
def _rigid(T):
    """Split a 4x4 into (rotation with scale removed, translation)."""
    R = T[:3, :3]
    return R / np.linalg.norm(R, axis=0), T[:3, 3].copy()


# --------------------------------------------------------------------------
# Selecting what is body and what is appendage
# --------------------------------------------------------------------------
def _norm_ids(ids, name):
    if ids is None:
        return None
    if isinstance(ids, (str, int)):
        ids = [ids]
    ids = [str(i).strip() for i in ids]
    if not ids:
        raise ValueError(f"{name} is empty")
    return ids


def _make_entry(objs, oi, part_idx=None):
    """A movable thing: a whole build-item object, or one part (component) inside an object."""
    o = objs[oi]
    if part_idx is None:
        return {"id": o["object_id"], "obj_idx": oi, "part_idx": None,
                "unit_idx": list(range(len(o["parts"]))),
                "world": o["world"], "meshes": o["part_worlds"]}
    return {"id": f"{o['object_id']}/{o['part_ids'][part_idx]}", "obj_idx": oi, "part_idx": part_idx,
            "unit_idx": [part_idx], "world": o["part_worlds"][part_idx], "meshes": [o["part_worlds"][part_idx]]}


def available_ids(objs):
    out = []
    for o in objs:
        out.append(o["object_id"])
        if len(o["parts"]) > 1:
            out += [f"{o['object_id']}/{pid}" for pid in o["part_ids"]]
    return out


def resolve_entries(objs, ids):
    """Turn user ids into entries. '6' = the whole object 6; '4/2' = part 2 inside object 4."""
    by_id = {o["object_id"]: i for i, o in enumerate(objs)}
    out = []
    for tok in ids:
        oid, _, pid = tok.partition("/")
        if oid not in by_id:
            raise ValueError(f"Unknown id '{tok}'. Ids on this plate: {', '.join(available_ids(objs))}")
        oi = by_id[oid]
        if not pid:
            out.append(_make_entry(objs, oi))
            continue
        matches = [k for k, x in enumerate(objs[oi]["part_ids"]) if x == pid]
        if len(matches) != 1:
            raise ValueError(f"Unknown or ambiguous part id '{tok}'. Ids on this plate: "
                             f"{', '.join(available_ids(objs))}")
        out.append(_make_entry(objs, oi, matches[0]))
    return out


def _overlaps(a, b):
    return a["obj_idx"] == b["obj_idx"] and (
        a["part_idx"] is None or b["part_idx"] is None or a["part_idx"] == b["part_idx"])


def _auto_entries(objs):
    """Every single-part object is one entry; a multi-part object contributes one entry per part."""
    out = []
    for oi, o in enumerate(objs):
        if len(o["parts"]) == 1:
            out.append(_make_entry(objs, oi))
        else:
            out += [_make_entry(objs, oi, k) for k in range(len(o["parts"]))]
    return out


def _entry_pose(objs, e):
    """World pose (4x4) that defines an entry's origin: object origin, or the part's own origin."""
    o = objs[e["obj_idx"]]
    return o["item_T"] if e["part_idx"] is None else o["item_T"] @ o["parts"][e["part_idx"]][1]


# --------------------------------------------------------------------------
# Writing moves back into the model XML
# --------------------------------------------------------------------------
def _patch_item_transform(model, oid, T):
    pat = re.compile(rf'(<item objectid="{re.escape(oid)}"[^>]*?transform=")[^"]*(")')
    model, n = pat.subn(lambda m: m.group(1) + format_3mf_transform(T) + m.group(2), model)
    if n != 1:
        raise RuntimeError(f"Could not patch the build item for object {oid}")
    return model


def _patch_component_transform(model, oid, comp_index, T):
    if len(re.findall(rf'<item objectid="{re.escape(oid)}"', model)) != 1:
        raise RuntimeError(f"Object {oid} is used by several build items; moving one of its parts "
                           f"would move them all.")
    m = re.search(rf'<object id="{re.escape(oid)}"[^>]*>.*?</object>', model, re.S)
    block = m.group(0)
    comps = list(re.finditer(r"<component\b[^>]*/>", block))
    c = comps[comp_index]
    tag = c.group(0)
    fmt = format_3mf_transform(T)
    if 'transform="' in tag:
        new = re.sub(r'transform="[^"]*"', f'transform="{fmt}"', tag)
    else:
        new = tag[:-2].rstrip() + f' transform="{fmt}"/>'
    block = block[:c.start()] + new + block[c.end():]
    return model[:m.start()] + block + model[m.end():]


def connect_joints(input_3mf, output_3mf=None, body_ids=None, appendage_ids=None, include_pivot=True,
                   rotation_format="euler", return_result=None, preview=False, preview_html=None,
                   radius_tolerance=0.8, match_facing=True, dedupe=None, plate=1, twist_deg=0.0, limb_mode="auto"):
    """Connect the best ball/socket pair on `plate`. See the module docstring.

    output_3mf    path to write the assembled 3MF, or None to only analyse.
    plate         plate number to work on (default 1).
    body_ids      ids that must NOT move (with appendage_ids). '6' = object 6, '4/2' = part 2 of object 4.
    appendage_ids ids that move TOGETHER as one rigid group. The ball/socket pair is searched
                  only between these two sets. Give both or neither; neither = automatic.
    dedupe        collapse identical copies on the plate (default: only in automatic mode).
    twist_deg     extra turn of the moved piece about the neck axis, after the automatic facing spin (default 0). Facing is only a guess for
                  pieces like legs, so the owner can correct it in 90 degree steps (D89).
    limb_mode     which way the moved piece's limb points: 'auto' (legs hang down, heads and tails point away from the body), 'outward' or 'down' (D91).
    preview       True to show the before/after view (browser, or preview_html file if given).
    return_result True/False to force returning the result dict; None (default) returns
                  it exactly when no output path was given.
    include_pivot add {"joint": {"pivot", "axis"}} to the result.
    rotation_format  "euler" (default, degrees) or "quaternion".
    """
    if rotation_format not in ("euler", "quaternion"):
        raise ValueError("rotation_format must be 'euler' or 'quaternion'")
    body_ids, appendage_ids = (body_ids or None), (appendage_ids or None)          # [] means "not given" = automatic
    body_ids, appendage_ids = _norm_ids(body_ids, "body_ids"), _norm_ids(appendage_ids, "appendage_ids")
    if (body_ids is None) != (appendage_ids is None):
        raise ValueError("Give both body_ids and appendage_ids, or neither (automatic mode).")
    explicit = body_ids is not None
    if return_result is None:
        return_result = output_3mf is None
    if dedupe is None:
        dedupe = not explicit

    _say(f"Loading {input_3mf}...")
    files = read_package(input_3mf)

    # 1. Chosen plate only - before anything else touches the geometry.
    files = strip_to_plate(files, plate)

    # 2. Load it (and, in automatic mode, collapse identical copies).
    objs = load_plate_objects(files)
    if dedupe:
        objs = dedupe_plate_objects(files, objs)
    _say(f"Kept {len(objs)} object(s) on plate {plate}.")

    # 3. Who is what.
    if explicit:
        body_entries = resolve_entries(objs, body_ids)
        app_entries = resolve_entries(objs, appendage_ids)
        for x in body_entries:
            for y in app_entries:
                if _overlaps(x, y):
                    raise ValueError(f"'{x['id']}' (body) and '{y['id']}' (appendage) are the same piece "
                                     f"or one contains the other.")
        for grp, name in ((body_entries, "body_ids"), (app_entries, "appendage_ids")):
            for i, x in enumerate(grp):
                if any(_overlaps(x, y) for y in grp[i + 1:]):
                    raise ValueError(f"{name} contains overlapping ids ('{x['id']}').")
        all_entries = body_entries + app_entries
        _say(f"Body: {', '.join(e['id'] for e in body_entries)} | "
              f"Appendage (moves together): {', '.join(e['id'] for e in app_entries)}")
    else:
        all_entries = _auto_entries(objs)
        body_entries = app_entries = None

    # 4. Detect balls & sockets per disconnected piece of every entry we care about.
    all_joints = []
    for ei, e in enumerate(all_entries):
        pieces = e["world"].split(only_watertight=False)
        _say(f"  {e['id']}: {len(pieces)} disconnected piece(s).")
        for pi, piece in enumerate(pieces):
            for j in detect_joints(piece, min_radius=2.5):
                j.update(entry=ei, piece_idx=pi, piece=piece)
                all_joints.append(j)
                _say(f"    [{e['id']} piece {pi}] {j['type']} (r={j['radius']:.2f}mm, "
                      f"rmse={j['rmse']:.3f}, pts={j['num_pts']})")
    balls = [j for j in all_joints if j["type"] == "ball"]
    sockets = [j for j in all_joints if j["type"] == "socket"]
    _say(f"Detected {len(balls)} candidate ball(s) and {len(sockets)} candidate socket(s).")

    n_body = len(body_entries) if explicit else 0

    def allowed(b, s_):
        if b["entry"] == s_["entry"]:
            return False
        if not explicit:
            return True
        # one joint on a body entry, the other on an appendage entry
        return (b["entry"] < n_body) != (s_["entry"] < n_body)

    pairs = []
    for b in balls:
        for s_ in sockets:
            if allowed(b, s_):
                rad_diff = abs(s_["radius"] - b["radius"])
                if rad_diff <= radius_tolerance:
                    pairs.append((b["rmse"] + s_["rmse"] + rad_diff * 0.2, b, s_))
    pairs.sort(key=lambda p: p[0])
    if not pairs:
        _say("\nNo ball/socket pair " + ("between the body and appendage ids " if explicit else "across different pieces ")
              + "within tolerance.")
        return None

    _say("\nBall/socket candidates (best first):")
    for score, b, s_ in pairs[:3]:
        _say(f"    score {score:.3f}: ball r={b['radius']:.2f} ({all_entries[b['entry']]['id']} piece {b['piece_idx']}) "
              f"<-> socket r={s_['radius']:.2f} ({all_entries[s_['entry']]['id']} piece {s_['piece_idx']})")
    _, ball, sock = pairs[0]
    if explicit:
        moving, fixed = (ball, sock) if ball["entry"] >= n_body else (sock, ball)
        group = app_entries
    else:
        # automatic: the smaller of the two pieces moves
        vol = lambda j: np.prod(all_entries[j["entry"]]["world"].extents)
        moving, fixed = (sock, ball) if vol(sock) <= vol(ball) else (ball, sock)
        group = [all_entries[moving["entry"]]]
    mover_e, anchor_e = all_entries[moving["entry"]], all_entries[fixed["entry"]]
    _say(f"\n-> Connecting SINGLE joint: ball ({all_entries[ball['entry']]['id']}, r={ball['radius']:.2f}mm) "
          f"<-> socket ({all_entries[sock['entry']]['id']}, r={sock['radius']:.2f}mm); "
          f"moving {', '.join(e['id'] for e in group)}")

    # 5. Seat, then spin.
    for j in (moving, fixed):
        j["plane"] = find_mating_plane(j["piece"], j)
    if moving["plane"] and fixed["plane"]:
        M = seat_transform(moving, fixed)
        tilt = np.degrees(np.arccos(np.clip(-moving["plane"]["n"] @ fixed["plane"]["n"], -1, 1)))
        if match_facing:
            if limb_mode not in LIMB_MODES:
                raise ValueError(f"limb_mode must be one of {', '.join(LIMB_MODES)}")
            # The limb is the whole moved group's middle seen from the joint (not just the piece holding the joint, which can be a small stub), and
            # it is aimed at 'outward' or 'down' (see limb_target). The body's up is its own model's +Z carried by its build-item transform.
            gv = np.concatenate([np.asarray(e["world"].vertices) for e in group])
            limb = gv.mean(axis=0) - moving["center"]
            o_anchor = objs[anchor_e["obj_idx"]]
            R = np.asarray(o_anchor.get("item_T", np.eye(4)))[:3, :3]
            body_up = R @ np.array([0.0, 0.0, 1.0])
            body_up = body_up / np.linalg.norm(body_up) if np.linalg.norm(body_up) > 1e-9 else None
            target, why = limb_target(anchor_e["world"], body_up, fixed["center"], limb_mode)
            S, spin_deg = facing_spin(M, moving, fixed, limb, target)
            M = S @ M
            _say(f"   Spinning {mover_e['id']} {spin_deg:+.1f} deg about the neck axis so its limb points {why}.")
        if twist_deg:
            M = spin_about_axis(fixed["center"], fixed["plane"]["n"], np.radians(float(twist_deg))) @ M
            _say(f"   Extra twist of {float(twist_deg):+.1f} deg about the neck axis (owner's correction).")
        _say(f"   Moving {mover_e['id']}: tilting {tilt:.1f} deg so its flat face lies "
              f"flush on the other piece's flat face "
              f"(face areas {moving['plane']['area']:.0f} / {fixed['plane']['area']:.0f} mm2)")
    else:
        M = np.eye(4)
        M[:3, 3] = fixed["center"] - moving["center"]
        missing = "moving" if not moving["plane"] else "fixed"
        _say(f"   WARNING: no flat face found beside the {missing} joint - moving {mover_e['id']} "
              f"only to line up the ball and socket centres (no tilt).")
        moving["plane"] = fixed["plane"] = None

    # 6. New poses. Every member of the group gets the same world transform M.
    new_pose = {e["id"]: M @ _entry_pose(objs, e) for e in group}
    moved_units = {(e["obj_idx"], u) for e in group for u in e["unit_idx"]}
    if preview:
        colours = [face_colours(files, o) for o in objs]
        before_meshes = [o["world"].copy() for o in objs]
        after_meshes = []
        for oi, o in enumerate(objs):
            ms = [m.copy() for m in o["part_worlds"]]
            for u in range(len(ms)):
                if (oi, u) in moved_units:
                    ms[u].apply_transform(M)
            after_meshes.append(trimesh.util.concatenate(ms) if len(ms) > 1 else ms[0])

    if output_3mf:
        model = files[MODEL_PATH].decode("utf-8")
        for e in group:
            o = objs[e["obj_idx"]]
            if e["part_idx"] is None:
                model = _patch_item_transform(model, o["object_id"], M @ o["item_T"])
            else:
                comp_T = o["parts"][e["part_idx"]][1]
                new_comp = np.linalg.inv(o["item_T"]) @ M @ o["item_T"] @ comp_T
                model = _patch_component_transform(model, o["object_id"], e["part_idx"], new_comp)
                _say(f"   NOTE: part {e['id']} moved by editing its 3MF component transform. Bambu Studio also "
                      f"keeps its own per-part 'matrix' in model_settings.config, which is left as is; check "
                      f"the result in the slicer before relying on it.")
        files[MODEL_PATH] = model.encode("utf-8")
        write_package(files, output_3mf)
        _say(f"Saved plate {plate} assembled 3MF to {output_3mf}")

        # Verify straight from the file we just wrote.
        saved = load_plate_objects(read_package(output_3mf))
        so = next(c for c in saved if c["object_id"] == objs[mover_e["obj_idx"]]["object_id"])
        u = mover_e["unit_idx"][0]
        old_world_T = objs[mover_e["obj_idx"]]["item_T"] @ objs[mover_e["obj_idx"]]["parts"][u][1]
        applied = (so["item_T"] @ so["parts"][u][1]) @ np.linalg.inv(old_world_T)
        centre = (applied @ np.append(moving["center"], 1.0))[:3]
        if moving["plane"]:
            n_new = applied[:3, :3] @ moving["plane"]["n"]
            p_new = (applied @ np.append(moving["plane"]["n"] * moving["plane"]["d"], 1.0))[:3]
            n_f = fixed["plane"]["n"]
            angle = np.degrees(np.arccos(np.clip(-n_new @ n_f, -1, 1)))
            gap = float(n_f @ p_new - fixed["plane"]["d"])
            lateral = centre - fixed["center"]
            lateral = np.linalg.norm(lateral - (lateral @ n_f) * n_f)
            if match_facing and not twist_deg:
                fm = applied[:3, :3] @ limb
                ff = target
                pa, pb = fm - (fm @ n_f) * n_f, ff - (ff @ n_f) * n_f
                off = np.degrees(np.arccos(np.clip(pa @ pb / (np.linalg.norm(pa) * np.linalg.norm(pb)), -1, 1)))
                _say(f"Verified from saved file: facing directions differ by {off:.3f} deg in the joint plane.")
            _say(f"Verified from saved file: faces are {angle:.3f} deg from parallel and "
                  f"{abs(gap):.4f} mm apart (flush); ball/socket centres {lateral:.4f} mm off sideways, "
                  f"{abs((centre - fixed['center']) @ n_f):.2f} mm off along the neck axis.")
        else:
            _say(f"Verified from saved file: ball and socket centres are "
                  f"{np.linalg.norm(centre - fixed['center']):.4f} mm apart.")

    if preview:
        show_browser_before_after(list(zip(before_meshes, colours)), list(zip(after_meshes, colours)), preview_html)

    if not return_result:
        return None

    # 7. Result, in the body's frame (body origin = 0, body axes, real mm).
    R_body, t_body = _rigid(_entry_pose(objs, anchor_e))

    def rel(pose):
        R_a, t_a = _rigid(pose)
        pos = R_body.T @ (t_a - t_body)
        R_rel = R_body.T @ R_a
        rot = (Rotation.from_matrix(R_rel).as_euler("xyz", degrees=True) if rotation_format == "euler"
               else Rotation.from_matrix(R_rel).as_quat())          # quaternion: x, y, z, w
        return [round(float(v), 4) for v in (*pos, *rot)]

    result = {
        "plate": plate,
        "body": anchor_e["id"],
        "appendage": {"id": mover_e["id"], "relative_position": rel(new_pose[mover_e["id"]])},
    }
    # Plate space, for previews and Blender only: what to apply to every appendage, and where each piece sat before the move.
    result["world_transform"] = [[round(float(v), 7) for v in row] for row in M]
    result["poses_before"] = {e["id"]: [[round(float(v), 7) for v in row] for row in _entry_pose(objs, e)] for e in [anchor_e, *group]}
    others = [e for e in group if e["id"] != mover_e["id"]]
    if others:
        result["moved_with"] = [{"id": e["id"], "relative_position": rel(new_pose[e["id"]])} for e in others]
    if include_pivot:
        # Ball centre and the neck-plane normal (out of the stalk towards the ball), after the move.
        ball_moves = moving is ball
        centre_w = (M @ np.append(ball["center"], 1.0))[:3] if ball_moves else ball["center"]
        plane = ball.get("plane")
        axis_w = None
        if plane is not None:
            axis_w = (M[:3, :3] @ plane["n"]) if ball_moves else plane["n"]
        result["joint"] = {
            "pivot": [round(float(v), 4) for v in R_body.T @ (centre_w - t_body)],
            "axis": None if axis_w is None else [round(float(v), 6) for v in R_body.T @ (axis_w / np.linalg.norm(axis_w))],
        }
    return result


connect_plate1_single_joint = connect_joints      # old name, kept so existing scripts still work


def main(argv=None):
    ap = argparse.ArgumentParser(description="Connect the best ball/socket pair on one plate of a Bambu/Orca 3MF.")
    ap.add_argument("input", help="input .3mf")
    ap.add_argument("output", nargs="?", help="output .3mf (omit to only analyse and print the result)")
    ap.add_argument("--plate", type=int, default=1, help="plate number (default 1)")
    ap.add_argument("--body-ids", metavar="IDS", help="comma-separated ids that must not move, e.g. 6 or 4/1,4/3")
    ap.add_argument("--appendage-ids", metavar="IDS", help="comma-separated ids that move together, e.g. 20 or 4/2")
    ap.add_argument("--dedupe", action=argparse.BooleanOptionalAction, default=None,
                    help="collapse identical copies on the plate (default: only without --body-ids)")
    ap.add_argument("--tolerance", type=float, default=0.8, help="max ball/socket radius difference in mm")
    ap.add_argument("--preview", action="store_true", help="show the before/after preview")
    ap.add_argument("--preview-html", metavar="FILE", help="write the preview to FILE instead of opening a browser")
    ap.add_argument("--no-spin", action="store_true", help="skip the facing-direction spin")
    ap.add_argument("--result", action="store_true", help="print the result JSON even when writing an output file")
    ap.add_argument("--pivot", action="store_true", help="include the ball joint pivot and axis in the result")
    ap.add_argument("--rotation-format", choices=["euler", "quaternion"], default="euler")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    res = connect_joints(a.input, a.output, plate=a.plate, radius_tolerance=a.tolerance,
                         preview=a.preview or bool(a.preview_html), preview_html=a.preview_html,
                         match_facing=not a.no_spin, return_result=True if a.result or not a.output else None,
                         include_pivot=a.pivot, rotation_format=a.rotation_format,
                         body_ids=a.body_ids.split(",") if a.body_ids else None,
                         appendage_ids=a.appendage_ids.split(",") if a.appendage_ids else None,
                         dedupe=a.dedupe)
    if a.result or not a.output:
        print(json.dumps(res, indent=2))
    return 0 if res is not None or a.output else 1


if __name__ == "__main__":
    sys.exit(main())
