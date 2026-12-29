"""Runs INSIDE Blender (not in Forge's Python):  blender -b --factory-startup --python build_scene.py -- <spec.json>

Builds the product's scene from the spec Forge wrote: one mesh object per part, one material per colour slot, everything named and tagged with Forge's ids. Saves the .blend named in the spec and prints one line starting with FORGE_RESULT: and a JSON object. Shared helpers are in forge_common.py next to it.

It uses only long-standing Blender API (bpy.data, no operators except save), reports a Principled input name it cannot find instead of failing,
and never reads or writes anything except the spec, the mesh file and the .blend named in the spec. Written against Blender 4.x/5.x names;
verified in Blender 5.0.1 only (D62)."""
import json
import sys
import traceback

import bpy
import numpy as np
from mathutils import Vector

sys.path.insert(0, (sys.argv[sys.argv.index("--") + 2:] or [None])[0] or __import__("os").path.dirname(__import__("os").path.abspath(__file__)))
import forge_common as fc                            # noqa: E402  (found through the scripts folder Forge passes after the spec path)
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

    counts = {"parts": 0, "objects": 0, "triangles": 0}
    part_objs = {}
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
            "warnings": fc.warnings}


try:
    result = main()
except Exception as exc:  # report instead of leaving Forge with a bare exit code
    result = {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc), "trace": traceback.format_exc()[-1500:], "warnings": fc.warnings}
print(RESULT_TAG + json.dumps(result))
sys.stdout.flush()
if not result.get("ok"):
    sys.exit(3)
