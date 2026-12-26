"""Runs INSIDE Blender:  blender -b --factory-startup --python read_scene.py -- <spec.json> <scripts folder>

Opens the saved scene read-only (it never saves) and reports what the owner set up in Blender: every camera (place, lens, picture size) and the
joints' current values (the pose). Forge stores them. Prints one FORGE_RESULT: line. Verified in Blender 5.0.1 only (D63)."""
import json
import math
import sys
import traceback

import bpy

sys.path.insert(0, (sys.argv[sys.argv.index("--") + 2:] or [None])[0] or __import__("os").path.dirname(__import__("os").path.abspath(__file__)))
import forge_common as fc  # noqa: E402


def main():
    with open(sys.argv[sys.argv.index("--") + 1], encoding="utf-8") as f:
        spec = json.load(f)
    bpy.ops.wm.open_mainfile(filepath=spec["blend"])
    scene = bpy.context.scene
    bpy.context.view_layer.update()
    cams = []
    for o in bpy.data.objects:
        if o.type != "CAMERA":
            continue
        d = o.data
        loc, quat = o.matrix_world.translation, o.matrix_world.to_quaternion()
        cams.append({"name": o.name, "kind": "ORTHO" if d.type == "ORTHO" else "PERSP", "lens_mm": float(d.lens), "sensor_mm": float(d.sensor_width),
                     "ortho_scale": float(d.ortho_scale) if d.type == "ORTHO" else None, "location": [float(x) for x in loc],
                     "quaternion": [float(quat.w), float(quat.x), float(quat.y), float(quat.z)],
                     "resolution_x": int(scene.render.resolution_x), "resolution_y": int(scene.render.resolution_y),
                     "is_scene_camera": scene.camera is not None and scene.camera.name == o.name})
    pose = fc.read_pose()
    if not fc.joint_empties():
        fc.warn("the scene has no Forge joints, so there is no pose to read")
    return {"ok": True, "blender": bpy.app.version_string, "cameras": cams, "pose": pose, "warnings": fc.warnings}


try:
    result = main()
except Exception as exc:
    result = {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc), "trace": traceback.format_exc()[-1500:], "warnings": fc.warnings}
print(fc.RESULT_TAG + json.dumps(result))
sys.stdout.flush()
if not result.get("ok"):
    sys.exit(3)
