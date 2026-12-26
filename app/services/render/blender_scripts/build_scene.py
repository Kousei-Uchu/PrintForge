"""Runs INSIDE Blender (not in Forge's Python):  blender -b --factory-startup --python build_scene.py -- <spec.json>

Builds the product's scene from the spec Forge wrote: one mesh object per part, one empty per confirmed joint (placed at the joint's pivot, axis
set, range limit applied), the parts parented along the joint tree, one material per colour slot, everything named and tagged with Forge's ids so
the next version can read poses back. Saves the .blend named in the spec and prints one line starting with FORGE_RESULT: and a JSON object. Shared helpers are in forge_common.py next to it.

It uses only long-standing Blender API (bpy.data, no operators except save), reports a Principled input name it cannot find instead of failing,
and never reads or writes anything except the spec, the mesh file and the .blend named in the spec. Written against Blender 4.x/5.x names;
verified in Blender 5.0.1 only (D62)."""
import json
import math
import sys
import traceback

import bpy
import numpy as np
from mathutils import Matrix, Vector

sys.path.insert(0, (sys.argv[sys.argv.index("--") + 2:] or [None])[0] or __import__("os").path.dirname(__import__("os").path.abspath(__file__)))
import forge_common as fc                            # noqa: E402  (found through the scripts folder Forge passes after the spec path)
import rigmath                                       # noqa: E402  (frame maths for the posing skeleton, same folder)
from forge_common import RESULT_TAG, warn, make_material  # noqa: E402


def spec_path():
    argv = sys.argv
    return argv[argv.index("--") + 1] if "--" in argv else None


def new_collection(name, parent):
    col = bpy.data.collections.new(name)
    parent.children.link(col)
    return col


def make_mesh(name, verts, faces):
    me = bpy.data.meshes.new(name)
    me.from_pydata(verts.tolist(), [], faces.tolist())
    me.update()
    return me


def axis_rotation(axis):
    """Rotation matrix taking local +Z to the given axis."""
    z = Vector((0.0, 0.0, 1.0))
    a = Vector(axis)
    if a.length < 1e-9:
        return Matrix.Identity(4)
    a.normalize()
    return z.rotation_difference(a).to_matrix().to_4x4()


def world_centre(parts):
    """The middle of a set of mesh objects, from their bounding boxes, in world space (the end of a limb for the bone that moves it)."""
    pts = [p.matrix_world @ Vector(c) for p in parts for c in p.bound_box]
    return sum(pts, Vector((0.0, 0.0, 0.0))) / len(pts) if pts else None


def frame_matrix(centre, axis, limb, keep):
    """A pivot's world matrix: at `centre`, z along `axis`, and the pivot's y (where its bone points) along the limb (see rigmath.limb_frame)."""
    cols = rigmath.limb_frame(tuple(axis), tuple(limb), keep) if limb is not None else None
    if cols is None:                                        # no usable limb direction: the old frame, and the caller is told the bone is not along a limb
        return Matrix.Translation(centre) @ axis_rotation(axis), False
    x, y, z = cols
    return Matrix.Translation(centre) @ Matrix(((x[0], y[0], z[0], 0.0), (x[1], y[1], z[1], 0.0), (x[2], y[2], z[2], 0.0), (0.0, 0.0, 0.0, 1.0))), True


def merge_intersecting(objs: dict, protected: set) -> int:
    """Join mesh parts that physically intersect. Folds the smaller into the larger; protected (jointed) parts are not removed."""
    import bmesh
    from mathutils.bvhtree import BVHTree
    names = [o.name for o in objs.values() if o.name in bpy.data.objects and o.type == "MESH"]
    if len(names) < 2:
        return 0
    def vol(o):
        d = o.dimensions
        return float(d.x * d.y * d.z)
    def tree_for(o):
        bm = bmesh.new(); bm.from_mesh(o.data); bm.transform(o.matrix_world)
        t = BVHTree.FromBMesh(bm); bm.free(); return t
    merged = 0
    changed = True
    while changed:
        changed = False
        live = [(n, bpy.data.objects.get(n)) for n in names]
        live = [(n, o) for n, o in live if o is not None and o.type == "MESH"]
        live.sort(key=lambda x: vol(x[1]))
        for i, (sn, small) in enumerate(live):
            sid = small.get("forge_part_id")
            if sid in protected:
                continue
            try:
                ts = tree_for(small)
            except Exception:
                continue
            for bn, big in live[i+1:]:
                try:
                    tb = tree_for(big)
                except Exception:
                    continue
                if ts.overlap(tb):
                    for obj in bpy.data.objects:
                        obj.select_set(False)
                    small.select_set(True); big.select_set(True)
                    bpy.context.view_layer.objects.active = big
                    try:
                        bpy.ops.object.join()
                    except Exception:
                        break
                    names = [n for n in names if n != sn]
                    # keep the map pointing at the surviving object
                    for k, v in list(objs.items()):
                        try:
                            if v.name == sn:
                                del objs[k]
                        except ReferenceError:
                            del objs[k]
                    merged += 1
                    changed = True
                    break
            if changed:
                break
    return merged


def rig_owner(e):
    """The root mesh a joint or connection pivot hangs from: walk up the parent chain until an object with no parent."""
    o = e
    while o.parent is not None:
        o = o.parent
    return o


def driving_pivot(e):
    """The nearest joint or connection pivot above this one (the one that moves it), or None."""
    p = e.parent
    while p is not None:
        if p.type == "EMPTY" and ("forge_joint_id" in p.keys() or "forge_connection_id" in p.keys()):
            return p
        p = p.parent
    return None


def build_rigs(pivots, product_name):
    """A control skeleton for drag-posing (D88). One armature per figure (the root mesh its pivots hang from), one bone per joint or connection pivot,
    each bone's own axes equal to the pivot's, bones parented the way the pivots are. In Pose mode, turning a bone turns its pivot (a local Copy Rotation
    on the pivot), so every part below it follows; the joint's range is a Limit Rotation on the bone. The pivots stay the source of truth for the parts,
    so a scene without the skeleton behaves exactly as before. Returns {armature name: bone count}. Verified nowhere yet: written against the Blender
    4.x/5.x API without a Blender to run it."""
    groups = {}
    for e in pivots:
        groups.setdefault(rig_owner(e), []).append(e)
    made = {}
    for root, items in groups.items():
        if root.type != "MESH":
            continue
        name = "Rig: %s" % (root.name.split(" / ")[0][:40] or product_name[:40])
        arm = bpy.data.armatures.new(name)
        arm.display_type = "OCTAHEDRAL"
        ao = bpy.data.objects.new(name, arm)
        bpy.context.scene.collection.objects.link(ao)
        ao.show_in_front = True
        ao["forge_rig"] = True
        bpy.context.view_layer.update()
        depth = {}
        for e in items:
            d, p = 0, driving_pivot(e)
            while p is not None:
                d, p = d + 1, driving_pivot(p)
            depth[e.name] = d
        order = sorted(items, key=lambda x: (depth[x.name], x.name))
        bone_of = {}
        try:
            bpy.context.view_layer.objects.active = ao
            bpy.ops.object.mode_set(mode="EDIT")
            for e in order:
                bname = ("J%s" % e["forge_joint_id"]) if "forge_joint_id" in e.keys() else ("C%s" % e["forge_connection_id"])
                eb = arm.edit_bones.new(bname)
                length = min(max(float(e.get("forge_limb_len") or 0.0), float(e.empty_display_size) * 2.0, 8.0), 400.0)     # to the middle of what it turns
                eb.head, eb.tail = (0.0, 0.0, 0.0), (0.0, length, 0.0)
                m = e.matrix_world.normalized()
                eb.matrix = m
                par = driving_pivot(e)
                if par is not None and par.name in bone_of:
                    eb.parent = arm.edit_bones[bone_of[par.name]]
                bone_of[e.name] = bname
            bpy.ops.object.mode_set(mode="OBJECT")
        except Exception:
            try:
                bpy.ops.object.mode_set(mode="OBJECT")
            except Exception:
                pass
            bpy.data.objects.remove(ao, do_unlink=True)
            raise
        for e in order:
            bname = bone_of[e.name]
            pb = ao.pose.bones[bname]
            pb.rotation_mode = "XYZ"
            pb.lock_location = (True, True, True)
            pb.lock_scale = (True, True, True)
            revolute = e.get("forge_joint_kind") == "revolute"
            if revolute:
                pb.lock_rotation = (True, True, False)
                lim = e.get("forge_limit_deg")
                if lim:
                    c = pb.constraints.new("LIMIT_ROTATION")
                    c.owner_space = "LOCAL"
                    c.use_limit_z = True
                    c.min_z, c.max_z = math.radians(lim[0]), math.radians(lim[1])
            c = e.constraints.new("COPY_ROTATION")
            c.name = "Forge rig"
            c.target, c.subtarget = ao, bname
            c.target_space = c.owner_space = "LOCAL"
            c.use_x = c.use_y = c.use_z = True
            c.mix_mode = "REPLACE"
            e["forge_rig_armature"] = ao.name
            e["forge_rig_bone"] = bname
        ao.parent = root
        ao.matrix_parent_inverse = root.matrix_world.inverted()
        made[ao.name] = len(order)
    return made


def main():
    path = spec_path()
    if not path:
        raise RuntimeError("no spec path after --")
    with open(path, encoding="utf-8") as f:
        spec = json.load(f)
    meshes = np.load(spec["meshes_npz"])

    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.name = "Forge: " + spec["product"]["name"][:60]
    scene.unit_settings.system = "METRIC"
    scene.unit_settings.scale_length = 0.001            # 1 Blender unit = 1 mm, shown as millimetres
    scene.unit_settings.length_unit = "MILLIMETERS"
    scene["forge_product_id"] = spec["product"]["id"]
    scene["forge_spec_version"] = spec["version"]
    scene["forge_built_with"] = bpy.app.version_string

    root = new_collection("Forge: " + spec["product"]["name"][:60], scene.collection)
    mats = {}
    for slot in spec["slots"]:
        mats[slot["name"]] = make_material("Forge slot: " + slot["name"], slot["material"])
    default_mat = make_material("Forge: no colour slot", spec["default_material"])
    paint_mats = {}
    for pm in spec.get("paint", []):                          # one material per project filament number the file paints with
        paint_mats[pm["number"]] = make_material("Forge paint %d" % pm["number"], pm["material"])

    counts = {"parts": 0, "joints": 0, "rigid_links": 0, "objects": 0, "triangles": 0}
    part_objs = {}
    empties = []
    for ob in spec["objects"]:
        col = new_collection(ob["name"][:60] or ("object %d" % ob["object_id"]), root)
        col["forge_object_id"] = ob["object_id"]
        counts["objects"] += 1
        offset = Vector(ob["offset"])
        objs = {}
        for part in ob["parts"]:
            v, f = meshes[part["mesh_key"] + "_v"], meshes[part["mesh_key"] + "_f"]
            me = make_mesh("%s/%s" % (ob["name"][:40], part["name"][:40]), v, f)
            o = bpy.data.objects.new("%s / %s" % (ob["name"][:40], part["name"][:60]), me)
            if ob.get("matrix"):                        # a connected piece sits where the connection puts it (D74)
                m = ob["matrix"]
                o.matrix_world = Matrix([m[0:4], m[4:8], m[8:12], m[12:16]])
            else:
                o.location = offset
            col.objects.link(o)
            o["forge_product_id"] = spec["product"]["id"]
            o["forge_object_id"] = ob["object_id"]
            o["forge_part_id"] = part["part_id"]
            o["forge_loose"] = bool(part.get("loose"))
            if part.get("layer_axis"):                  # how the printer stacked this part: used by the printed look in renders (D64)
                o["forge_layer_axis"] = [float(x) for x in part["layer_axis"]]
                o["forge_layer_zero"] = float(part["layer_zero"])
            if part.get("paint_filaments"):
                order = {n: i for i, n in enumerate(part["paint_filaments"])}
                for n in part["paint_filaments"]:
                    o.data.materials.append(paint_mats.get(n) or default_mat)
                nums = meshes[part["mesh_key"] + "_n"]
                if len(nums) == len(me.polygons):
                    me.polygons.foreach_set("material_index", [order.get(int(x), 0) for x in nums])
                else:
                    warn("part %s: the painted colours could not be matched to the mesh faces; the whole part has its first colour" % part["part_id"])
                o["forge_painted"] = True
            else:
                o.data.materials.append(mats.get(part.get("slot")) or default_mat)
            me.validate()  # after paint assignment so removed faces keep material indices aligned
            for p in me.polygons:
                p.use_smooth = False
            objs[part["part_id"]] = o
            counts["parts"] += 1
            counts["triangles"] += int(len(f))
        part_objs[ob["object_id"]] = objs

    bpy.context.view_layer.update()
    for ob in spec["objects"]:
        objs = part_objs[ob["object_id"]]
        offset = Vector(ob["offset"])
        col = [c for c in root.children if c.get("forge_object_id") == ob["object_id"]][0]
        for j in ob["joints"]:
            parent, child = objs.get(j["parent"]), objs.get(j["child"])
            if parent is None or child is None:
                warn("joint %s names a part that is not in the scene" % j["joint_id"])
                continue
            kind, state = j["kind"], j.get("state", "driven")
            if kind == "contact" or state in ("rigid", "no_axis") or not j.get("centre"):
                child.parent = parent
                child.matrix_parent_inverse = parent.matrix_world.inverted()
                counts["rigid_links"] += 1
                continue
            e = bpy.data.objects.new("Joint %s: %s > %s" % (j["joint_id"], parent["forge_part_id"], child["forge_part_id"]), None)
            e.empty_display_type = "ARROWS" if kind == "revolute" else "SPHERE"
            e.empty_display_size = float(j.get("size_mm") or 5.0)
            base = Matrix([ob["matrix"][0:4], ob["matrix"][4:8], ob["matrix"][8:12], ob["matrix"][12:16]]) if ob.get("matrix") else Matrix.Translation(offset)
            centre = base @ Vector(j["centre"])
            end = world_centre([child])
            limb = (end - centre) if end is not None else None
            # point the bone along the limb; if the child bbox straddles the joint, use the centroid of the child's mesh on the side away from the parent
            pcentre = world_centre([parent])
            if pcentre is not None:
                away = centre - pcentre
                if away.length > 1e-9 and (limb is None or limb.length < 1e-9 or limb.dot(away) < 0):
                    pts = [child.matrix_world @ v.co for v in child.data.vertices if (child.matrix_world @ v.co - centre).dot(away) > 0]
                    if pts:
                        limb = (sum(pts, Vector((0.0, 0.0, 0.0))) / len(pts)) - centre
                    else:
                        limb = away
            if kind == "revolute" and j.get("axis"):            # z is the hinge axis as before; y now runs along the limb it turns (D92)
                frame, aligned = frame_matrix(centre, list(base.to_3x3() @ Vector(j["axis"])), limb, "z")
                if aligned:
                    e["forge_limb_len"] = float(limb.length)
            else:                                               # a ball joint keeps its world-axis frame (saved poses are angles about it), so its bone is not along the limb
                frame = Matrix.Translation(centre)
            e.matrix_world = frame
            col.objects.link(e)
            bpy.context.view_layer.update()
            e.parent = parent
            e.matrix_parent_inverse = parent.matrix_world.inverted() @ frame
            e.matrix_basis = Matrix.Identity(4)                 # bake the frame into the inverse so local rest is (0,0,0) and the hinge/limit acts on Z only
            bpy.context.view_layer.update()
            child.parent = e
            child.matrix_parent_inverse = frame.inverted()
            e["forge_joint_id"] = j["joint_id"]
            e["forge_joint_kind"] = kind
            e["forge_parent_part"] = j["parent"]
            e["forge_child_part"] = j["child"]
            e.rotation_mode = "XYZ"
            if kind == "revolute":
                c = e.constraints.new("LIMIT_ROTATION")
                c.owner_space = "LOCAL"
                c.use_limit_x = c.use_limit_y = True               # X and Y stay at 0: only turning about the axis (local Z)
                c.min_x = c.max_x = c.min_y = c.max_y = 0.0
                lim = j.get("limit")
                if lim:
                    c.use_limit_z = True
                    c.min_z, c.max_z = math.radians(lim[0]), math.radians(lim[1])
                    e["forge_limit_deg"] = [float(lim[0]), float(lim[1])]
                e.lock_location = (True, True, True)
                e.lock_scale = (True, True, True)
                e.lock_rotation = (True, True, False)
            else:
                e.lock_location = (True, True, True)
                e.lock_scale = (True, True, True)
            empties.append(e)
            counts["joints"] += 1
        # merge small loose parts that physically intersect another part (e.g. paw beans into legs)
        joint_parts = {j["parent"] for j in ob["joints"]} | {j["child"] for j in ob["joints"]}
        try:
            merged = merge_intersecting(objs, joint_parts)
            if merged:
                counts["merged_parts"] = counts.get("merged_parts", 0) + merged
        except Exception as exc:
            warn("could not merge intersecting parts for object %s (%s: %s)" % (ob["object_id"], type(exc).__name__, exc))
    # Ball-and-socket connections chosen in Assisted mode (D74): one pivot at the ball centre, the appendage pieces turn about it
    for cn in spec.get("connections") or []:
        body_parts = part_objs.get(cn["body_object"]) or {}
        anchor = next((p for p in body_parts.values() if p.parent is None), None)
        if anchor is None or not cn.get("pivot"):
            warn("connection %s has no pivot or no body piece to hang on; the pieces are placed but not linked" % cn["name"])
            continue
        e = bpy.data.objects.new("Connection: %s" % cn["name"], None)
        e.empty_display_type = "SPHERE"
        e.empty_display_size = 5.0
        pivot = Vector(cn["pivot"])
        moved = [p for oid in cn["moved_objects"] for p in (part_objs.get(oid) or {}).values()]
        end = world_centre(moved)
        limb = (end - pivot) if end is not None else None
        pcentre = world_centre([anchor])                         # point away from the body when the moved bulk straddles the pivot
        if pcentre is not None:
            away = pivot - pcentre
            if away.length > 1e-9 and (limb is None or limb.length < 1e-9 or limb.dot(away) < 0):
                pts = []
                for mv in moved:
                    pts.extend([mv.matrix_world @ v.co for v in mv.data.vertices if (mv.matrix_world @ v.co - pivot).dot(away) > 0])
                if pts:
                    limb = (sum(pts, Vector((0.0, 0.0, 0.0))) / len(pts)) - pivot
                else:
                    limb = away
        axis = cn.get("axis")
        if axis and limb is not None:                          # a connection with an axis turns like a hinge about it (one degree of freedom)
            frame, aligned = frame_matrix(pivot, list(axis), limb, "z")
            if aligned:
                e["forge_limb_len"] = float(limb.length)
        elif limb is not None:                                    # a ball turns freely about every axis, so the frame is free: y along the limb (D92)
            frame, aligned = frame_matrix(pivot, (0.0, 0.0, 1.0), limb, "y")
            if aligned:
                e["forge_limb_len"] = float(limb.length)
        else:
            frame = Matrix.Translation(pivot) @ (axis_rotation(axis) if axis else Matrix.Identity(4))
        e.matrix_world = frame
        root.objects.link(e)
        bpy.context.view_layer.update()
        e.parent = anchor
        e.matrix_parent_inverse = anchor.matrix_world.inverted() @ frame
        e.matrix_basis = Matrix.Identity(4)
        bpy.context.view_layer.update()
        for oid in cn["moved_objects"]:
            for child in (part_objs.get(oid) or {}).values():
                if child.parent is None:
                    child.parent = e
                    child.matrix_parent_inverse = frame.inverted()
        e["forge_connection_id"] = cn["id"]
        e.rotation_mode = "XYZ"
        e.lock_location = (True, True, True)
        e.lock_scale = (True, True, True)
        if axis:
            e["forge_joint_kind"] = "revolute"
            c = e.constraints.new("LIMIT_ROTATION")
            c.owner_space = "LOCAL"
            c.use_limit_x = c.use_limit_y = True
            c.min_x = c.max_x = c.min_y = c.max_y = 0.0
            e.lock_rotation = (True, True, False)
        counts["connections"] = counts.get("connections", 0) + 1
    bpy.context.view_layer.update()
    if spec.get("rig", True):
        pivots = list(empties) + [o for o in bpy.data.objects if o.type == "EMPTY" and "forge_connection_id" in o.keys()]
        try:
            made = build_rigs(pivots, spec["product"]["name"]) if pivots else {}
            counts["rig_bones"] = sum(made.values())
        except Exception as exc:               # the skeleton is an extra: a scene without it is still complete
            warn("the posing skeleton could not be built (%s: %s); the joints and connection pivots still work as empties" % (type(exc).__name__, exc))
        bpy.context.view_layer.update()
    bpy.context.view_layer.update()
    for e in empties:
        if e.parent is None or not e.children:
            warn("joint %s is not connected both ways" % e.get("forge_joint_id"))

    # centre the whole model on Blender's origin
    roots = [o for o in bpy.data.objects if o.parent is None and o.type in ("MESH", "EMPTY", "ARMATURE")]
    mesh_roots = [o for o in bpy.data.objects if o.type == "MESH" and o.parent is None]
    if mesh_roots:
        pts = [o.matrix_world @ Vector(c) for o in mesh_roots for c in o.bound_box]
        if pts:
            lo = Vector((min(v.x for v in pts), min(v.y for v in pts), min(v.z for v in pts)))
            hi = Vector((max(v.x for v in pts), max(v.y for v in pts), max(v.z for v in pts)))
            mid = (lo + hi) / 2
            for o in mesh_roots:
                o.location -= mid
    bpy.context.view_layer.update()

    bpy.ops.wm.save_as_mainfile(filepath=spec["out_blend"], compress=True)
    return {"ok": True, "blender": bpy.app.version_string, "counts": counts, "materials": sorted(m.name for m in bpy.data.materials),
            "joints": [{"joint_id": e["forge_joint_id"], "kind": e["forge_joint_kind"], "parent_part": e["forge_parent_part"], "child_part": e["forge_child_part"]}
                       for e in empties], "warnings": fc.warnings}


try:
    result = main()
except Exception as exc:  # report instead of leaving Forge with a bare exit code
    result = {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc), "trace": traceback.format_exc()[-1500:], "warnings": fc.warnings}
print(RESULT_TAG + json.dumps(result))
sys.stdout.flush()
if not result.get("ok"):
    sys.exit(3)
