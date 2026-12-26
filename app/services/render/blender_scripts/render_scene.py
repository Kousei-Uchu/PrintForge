"""Runs INSIDE Blender:  blender -b --factory-startup --python render_scene.py -- <spec.json> <scripts folder>

Opens the saved scene (never saves it), and for each job in the spec: sets the colour slots' materials from the recipes given (that is how one
scene makes every variant), puts the joints in the pose given, frames the camera (Forge's automatic three-quarter view, or the camera given),
adds a plain studio set-up (soft world light, three area lights, a floor) because the scene has none, and renders with Cycles and the denoiser to a
PNG. With the printed look on, layer lines are added to the materials from the slicer's saved layer heights (a bump that follows the layers, see
layer_image and add_layer_nodes). One FORGE_PROGRESS: line per finished image, one FORGE_RESULT: line at the end. Verified in Blender 5.0.1 (CPU) only (D63)."""
import json
import math
import sys
import time
import traceback

import bpy
import numpy as np
from mathutils import Vector

sys.path.insert(0, (sys.argv[sys.argv.index("--") + 2:] or [None])[0] or __import__("os").path.dirname(__import__("os").path.abspath(__file__)))
import forge_common as fc  # noqa: E402

STUDIO = "Forge studio"



PX_PER_LAYER = 6
MAX_IMAGE_WIDTH = 16384


def layer_image(runs):
    """A one-pixel-high image holding the shape of a printed layer along the height of a print: 0 in the groove between layers, 1 at the crest of
    the bead, one such bump per layer, each as tall as that layer (so adaptive layer heights work). Returns (image, total height, mean layer height)."""
    heights = np.array([h for h, n in runs for _ in range(int(n))], dtype=np.float64)
    tops = np.cumsum(heights)
    total = float(tops[-1])
    n_px = int(min(MAX_IMAGE_WIDTH, max(64, math.ceil(total / (float(heights.min()) / PX_PER_LAYER)))))
    if n_px == MAX_IMAGE_WIDTH and total / n_px > float(heights.min()) / 3:
        fc.warn("the print has so many layers that the layer lines are drawn coarser than the thinnest layer")
    z = (np.arange(n_px) + 0.5) * (total / n_px)
    idx = np.minimum(np.searchsorted(tops, z, side="right"), len(heights) - 1)
    bottoms = np.concatenate([[0.0], tops[:-1]])
    v = np.clip((z - bottoms[idx]) / heights[idx], 0.0, 1.0)
    prof = np.sin(np.pi * v) ** 0.7                          # a rounded bead: flat-ish crest, narrow groove
    img = bpy.data.images.new("Forge layer profile", width=n_px, height=1, alpha=False, float_buffer=True)
    img.colorspace_settings.name = "Non-Color"              # BEFORE the pixels: changing the colour space afterwards wipes them (found in Blender 5.0.1)
    px = np.repeat(prof.astype(np.float32), 4)
    px[3::4] = 1.0
    img.pixels.foreach_set(px)
    if float(np.asarray(img.pixels[: 4 * min(n_px, 16)]).max()) <= 0.0:
        fc.warn("the layer pattern could not be written into the image; the printed look is off for this render")
    return img, total, float(heights.mean())


def add_layer_nodes(mat, axis, zero, total, img, strength, depth):
    """Make the material's normal follow the layers: height of the surface point above the bed (axis . point - zero, in the part's own coordinates,
    so the lines stay with the part when it is posed) -> position in the layer image -> bump."""
    nt = mat.node_tree
    bsdf = next(n for n in nt.nodes if n.type == "BSDF_PRINCIPLED")
    tc = nt.nodes.new("ShaderNodeTexCoord")
    dot = nt.nodes.new("ShaderNodeVectorMath")
    dot.operation = "DOT_PRODUCT"
    dot.inputs[1].default_value = tuple(axis)
    sub = nt.nodes.new("ShaderNodeMath")
    sub.operation = "SUBTRACT"
    sub.inputs[1].default_value = float(zero)
    div = nt.nodes.new("ShaderNodeMath")
    div.operation = "DIVIDE"
    div.inputs[1].default_value = float(total)
    comb = nt.nodes.new("ShaderNodeCombineXYZ")
    comb.inputs["Y"].default_value = 0.5
    tex = nt.nodes.new("ShaderNodeTexImage")
    tex.image = img
    tex.interpolation = "Linear"
    tex.extension = "EXTEND"
    bump = nt.nodes.new("ShaderNodeBump")
    bump.inputs["Strength"].default_value = float(strength)
    bump.inputs["Distance"].default_value = float(depth)
    L = nt.links.new
    L(tc.outputs["Object"], dot.inputs[0])
    L(dot.outputs["Value"], sub.inputs[0])
    L(sub.outputs["Value"], div.inputs[0])
    L(div.outputs["Value"], comb.inputs["X"])
    L(comb.outputs["Vector"], tex.inputs["Vector"])
    L(tex.outputs["Color"], bump.inputs["Height"])
    L(bump.outputs["Normal"], bsdf.inputs["Normal"])


def part_objects():
    return [o for o in bpy.data.objects if o.type == "MESH" and "forge_part_id" in o.keys() and not o.name.startswith(STUDIO)]


def bounds():
    """World-space box of every part, posed (constraints applied by the last view layer update)."""
    pts = [o.matrix_world @ Vector(c) for o in part_objects() for c in o.bound_box]
    lo = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    hi = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    return lo, hi


def clear_studio():
    for o in [o for o in bpy.data.objects if o.name.startswith(STUDIO)]:
        bpy.data.objects.remove(o, do_unlink=True)


def add_studio(lo, hi, transparent):
    clear_studio()
    scene = bpy.context.scene
    centre = (lo + hi) / 2
    r = max((hi - lo).length / 2, 1.0)
    # soft overall light from the world, plain light grey
    world = scene.world or bpy.data.worlds.new("Forge world")
    scene.world = world
    if getattr(world, "node_tree", None) is None:
        world.use_nodes = True
    bg = next((n for n in world.node_tree.nodes if n.type == "BACKGROUND"), None) or world.node_tree.nodes.new("ShaderNodeBackground")
    bg.inputs["Color"].default_value = (0.92, 0.92, 0.94, 1.0)
    bg.inputs["Strength"].default_value = 0.7
    out = next((n for n in world.node_tree.nodes if n.type == "OUTPUT_WORLD"), None) or world.node_tree.nodes.new("ShaderNodeOutputWorld")
    if not bg.outputs["Background"].links:
        world.node_tree.links.new(bg.outputs["Background"], out.inputs["Surface"])
    own_lights = [o for o in bpy.data.objects if o.type == "LIGHT" and o.name.startswith("Forge light")]     # lights the owner set up in Blender (D89)
    for name, direction, power, size in (() if own_lights else (("key", (-1.0, -1.2, 1.4), 1.0, 1.6), ("fill", (1.4, -0.8, 0.7), 0.35, 2.0), ("rim", (0.3, 1.5, 1.0), 0.6, 1.2))):
        ld = bpy.data.lights.new("%s %s" % (STUDIO, name), "AREA")
        ld.shape = "DISK"
        ld.size = r * size
        ld.energy = power * 1000.0 * (r / 10.0) ** 2 * 8.0        # watts scale with the square of the distance so a small and a large model look alike
        lo_ = bpy.data.objects.new("%s %s" % (STUDIO, name), ld)
        scene.collection.objects.link(lo_)
        d = Vector(direction).normalized() * r * 3.2
        lo_.location = centre + d
        lo_.rotation_euler = (centre - lo_.location).to_track_quat("-Z", "Y").to_euler()
    # floor
    me = bpy.data.meshes.new("%s floor" % STUDIO)
    s = r * 40
    me.from_pydata([(-s, -s, 0), (s, -s, 0), (s, s, 0), (-s, s, 0)], [], [(0, 1, 2, 3)])
    fl = bpy.data.objects.new("%s floor" % STUDIO, me)
    fl.location = (centre.x, centre.y, lo.z - 0.01)
    scene.collection.objects.link(fl)
    mat = bpy.data.materials.get("%s floor" % STUDIO) or bpy.data.materials.new("%s floor" % STUDIO)
    fc.fill_material(mat, {"inputs": {"Base Color": [0.9, 0.9, 0.9, 1.0], "Roughness": 0.8}})
    me.materials.clear()
    me.materials.append(mat)
    if transparent:
        fl.is_shadow_catcher = True
        scene.render.film_transparent = True
    else:
        scene.render.film_transparent = False


def make_camera(job, lo, hi):
    scene = bpy.context.scene
    for o in [o for o in bpy.data.objects if o.name == "%s camera" % STUDIO]:
        bpy.data.objects.remove(o, do_unlink=True)
    cam = bpy.data.cameras.new("%s camera" % STUDIO)
    co = bpy.data.objects.new("%s camera" % STUDIO, cam)
    scene.collection.objects.link(co)
    spec = job.get("camera")
    w, h = job["width"], job["height"]
    if spec:
        cam.type = "ORTHO" if spec["kind"] == "ORTHO" else "PERSP"
        cam.lens, cam.sensor_width = spec["lens_mm"] or 50.0, spec["sensor_mm"] or 36.0
        if spec.get("ortho_scale"):
            cam.ortho_scale = spec["ortho_scale"]
        co.location = spec["location"]
        co.rotation_mode = "QUATERNION"
        co.rotation_quaternion = spec["quaternion"]
    else:
        cam.lens, cam.sensor_width = 70.0, 36.0
        centre = (lo + hi) / 2
        r = max((hi - lo).length / 2, 1.0)
        narrow = cam.sensor_width * min(w, h) / max(w, h)
        fov = 2 * math.atan(narrow / (2 * cam.lens))
        dist = r / math.sin(fov / 2) * 1.12
        co.location = centre + Vector((1.0, -1.35, 0.75)).normalized() * dist
        co.rotation_euler = (centre - co.location).to_track_quat("-Z", "Y").to_euler()
    cam.clip_start, cam.clip_end = 0.1, 1.0e6
    scene.camera = co


def setup_device(use_gpu):
    scene = bpy.context.scene
    scene.cycles.device = "CPU"
    if not use_gpu:
        return "CPU"
    try:
        prefs = bpy.context.preferences.addons["cycles"].preferences
        for kind in ("OPTIX", "CUDA", "HIP", "METAL", "ONEAPI"):
            try:
                prefs.compute_device_type = kind
                prefs.get_devices()
            except Exception:
                continue
            gpus = [d for d in prefs.devices if d.type != "CPU"]
            if gpus:
                for d in prefs.devices:
                    d.use = d.type != "CPU"
                scene.cycles.device = "GPU"
                return "GPU (%s: %s)" % (kind, ", ".join(d.name for d in gpus))
        fc.warn("no GPU usable by Blender was found; the CPU was used")
    except Exception as exc:
        fc.warn("GPU setup failed (%s); the CPU was used" % exc)
    return "CPU"


def main():
    with open(sys.argv[sys.argv.index("--") + 1], encoding="utf-8") as f:
        spec = json.load(f)
    bpy.ops.wm.open_mainfile(filepath=spec["blend"])
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.render.image_settings.file_format = "PNG"
    scene.view_settings.view_transform = "Standard"     # true colours: the default tone mapping washes filament colours out
    device = setup_device(spec.get("use_gpu"))
    originals = {o.name: list(o.data.materials) for o in part_objects() if len(o.data.materials)}     # every material slot of every part (painted parts have several)
    layer_cache = {}
    done = []
    for i, job in enumerate(spec["jobs"]):
        t0 = time.time()
        for slot, recipe in (job.get("slots") or {}).items():
            mat = bpy.data.materials.get("Forge slot: " + slot)
            if mat is None:
                fc.warn("the scene has no material for colour slot '%s'; it was not recoloured" % slot)
                continue
            fc.fill_material(mat, recipe)
        for n, recipe in (job.get("paint") or {}).items():   # the file's painted colours, recoloured for this variant
            mat = bpy.data.materials.get("Forge paint " + str(n))
            if mat is None:
                fc.warn("the scene has no material for project filament %s; it was not recoloured (build the scene again in step 7)" % n)
                continue
            fc.fill_material(mat, recipe)
        for o in part_objects():                            # back to the plain slot materials, dropping the last job's layer copies
            if o.name in originals:
                for i, orig in enumerate(originals[o.name]):
                    cur = o.data.materials[i]
                    if cur is not orig:
                        o.data.materials[i] = orig
                        bpy.data.materials.remove(cur)
        layers = job.get("layers")
        if layers:
            tagged = [o for o in part_objects() if "forge_layer_axis" in o.keys() and o.name in originals]
            if not tagged:
                fc.warn("this scene was built before the printed look existed and has no layer directions; build it again in step 7 to use it")
            else:
                key = json.dumps(layers["runs"])
                if key not in layer_cache:
                    layer_cache[key] = layer_image(layers["runs"])
                img, total, mean_h = layer_cache[key]
                for o in tagged:
                    for i, orig in enumerate(originals[o.name]):
                        mat = orig.copy()
                        mat.name = orig.name + " (layers)"
                        add_layer_nodes(mat, list(o["forge_layer_axis"]), o["forge_layer_zero"], total, img, layers.get("strength", 1.0), 0.3 * mean_h)
                        o.data.materials[i] = mat
        missing = fc.apply_pose(job.get("pose"))
        if missing:
            fc.warn("pose joints not in the scene: %s" % ", ".join(str(m) for m in missing))
        lo, hi = bounds()
        add_studio(lo, hi, job["background"] == "transparent")
        make_camera(job, lo, hi)
        scene.render.resolution_x, scene.render.resolution_y, scene.render.resolution_percentage = job["width"], job["height"], 100
        scene.render.image_settings.color_mode = "RGBA" if job["background"] == "transparent" else "RGB"
        scene.cycles.samples = int(job["samples"])
        scene.cycles.use_denoising = bool(job.get("denoise", True))
        if scene.cycles.use_denoising:
            scene.cycles.denoiser = "OPENIMAGEDENOISE"
        scene.render.filepath = job["out"]
        bpy.ops.render.render(write_still=True)
        done.append({"id": job["id"], "out": job["out"], "seconds": round(time.time() - t0, 1)})
        fc.progress(job=job["id"], index=i + 1, of=len(spec["jobs"]), seconds=done[-1]["seconds"])
    return {"ok": True, "blender": bpy.app.version_string, "device": device, "images": done, "warnings": fc.warnings}


try:
    result = main()
except Exception as exc:
    result = {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc), "trace": traceback.format_exc()[-1500:], "warnings": fc.warnings}
print(fc.RESULT_TAG + json.dumps(result))
sys.stdout.flush()
if not result.get("ok"):
    sys.exit(3)
