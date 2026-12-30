"""Render a JointLab scene folder (scene.json + model.glb) to a PNG with Cycles.

    blender -b -P jointlab_scene.py -- <scene folder> <out.png> [--samples 128] [--blend out.blend]

The format is JointLab's docs/scene-format.md, version 1. Nothing here needs to know about joints.
"""
import argparse
import hashlib
import json
import math
import sys
from pathlib import Path

import bpy
import numpy as np
from mathutils import Matrix, Vector

MM = 0.001                      # Blender works in metres
POWER = 1.0                     # tune here: 1.0 lights a facing surface about as brightly as the JointLab preview
AMBIENT = 1.0
SOFT_RADIUS = 0.15              # light radius at softness 1, as a fraction of its distance


def linear(hex_colour):
    c = [int(hex_colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    return [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in c]


def load(folder):
    scene = json.loads((folder / "scene.json").read_text(encoding="utf-8"))
    if (scene.get("format"), scene.get("version")) != ("jointlab-scene", 1):
        raise SystemExit("not a jointlab-scene version 1 file")
    model = folder / scene["model"]["file"]
    if hashlib.sha256(model.read_bytes()).hexdigest() != scene["model"]["sha256"]:
        raise SystemExit("model.glb does not belong to this scene.json")
    return scene, model


def recolour(attribute, swaps):
    """Replace colours in a mesh's vertex colours: swaps is a list of [old hex, new hex]."""
    values = np.empty(len(attribute.data) * 4, np.float32)
    attribute.data.foreach_get("color", values)
    values = values.reshape(-1, 4)
    original = values[:, :3].copy()            # match against this, so one swap cannot feed another
    for old, new in swaps:
        values[np.abs(original - linear(old)).max(axis=1) < 0.006, :3] = linear(new)
    attribute.data.foreach_set("color", values.ravel())


def material(colour_attribute):
    mat = bpy.data.materials.new("print")
    mat.use_nodes = True
    nodes = mat.node_tree.nodes
    shader = nodes["Principled BSDF"]
    shader.inputs["Roughness"].default_value = 0.55
    shader.inputs["Base Color"].default_value = (0.35, 0.35, 0.35, 1)
    if colour_attribute:
        attr = nodes.new("ShaderNodeAttribute")
        attr.attribute_name = colour_attribute
        mat.node_tree.links.new(attr.outputs["Color"], shader.inputs["Base Color"])
    return mat


def add_parts(scene, model):
    bpy.ops.import_scene.gltf(filepath=str(model))
    meshes = {o.name: o for o in bpy.context.scene.objects if o.type == "MESH"}
    # the importer turns Y-up into Z-up, but these numbers are already Z-up
    undo = Matrix.Rotation(math.radians(90), 4, "X").inverted()
    placed = []
    for part in scene["parts"]:
        obj = meshes.pop(part["node"], None)
        if obj is None:
            raise SystemExit(f"model.glb has no node {part['node']}")
        obj.parent = None
        obj.matrix_world = Matrix.Scale(MM, 4) @ Matrix(part["matrix"]) @ undo
        colours = obj.data.color_attributes
        if len(colours) and scene.get("recolour"):
            recolour(colours[0], scene["recolour"])
        mat = material(colours[0].name if len(colours) else None)
        obj.data.materials.clear()
        obj.data.materials.append(mat)
        placed.append(obj)
    for extra in meshes.values():          # nodes the scene does not place are not part of the picture
        bpy.data.objects.remove(extra)
    bpy.context.view_layer.update()
    corners = [o.matrix_world @ Vector(c) for o in placed for c in o.bound_box]
    low = Vector(map(min, zip(*corners)))
    high = Vector(map(max, zip(*corners)))
    return low, high


def aim(obj, position, target):
    obj.location = position
    obj.rotation_euler = (target - position).to_track_quat("-Z", "Y").to_euler()
    bpy.context.collection.objects.link(obj)


def add_lights(scene, size):
    for i, spec in enumerate(scene["lights"]):
        light = bpy.data.lights.new(f"light {i + 1}", "SPOT")
        position = Vector(spec["position_mm"]) * MM
        target = Vector(spec["target_mm"]) * MM
        distance = (target - position).length
        # irradiance pi * brightness at the target, which a white diffuse surface shows as `brightness`
        light.energy = POWER * spec["brightness"] * 4 * math.pi ** 2 * distance ** 2
        light.color = linear(spec["color"])
        light.spot_size = 2 * min(1.2, math.atan(size / distance) + 0.15)
        light.spot_blend = spec["softness"]
        light.shadow_soft_size = SOFT_RADIUS * spec["softness"] * distance
        aim(bpy.data.objects.new(light.name, light), position, target)


def add_camera(spec):
    camera = bpy.data.cameras.new("camera")
    camera.lens = spec["focal_length_mm"]
    camera.sensor_width, camera.sensor_height = spec["sensor_mm"]
    camera.sensor_fit = "VERTICAL"
    camera.clip_start = 0.001
    obj = bpy.data.objects.new("camera", camera)
    aim(obj, Vector(spec["position_mm"]) * MM, Vector(spec["target_mm"]) * MM)
    bpy.context.scene.camera = obj


def size_sheet(spec, parts, low, high):
    """The side and end of the model next to each other on white, with their dimensions drawn."""
    size = spec["size"]
    length, width, height = (size[k] * MM for k in ("length", "width", "height"))
    span = max(length + width, height * 1.6)
    text, pad = 0.032 * span, 0.12 * span
    gap = max(0.16 * span, 8 * text)                  # room for a label wider than its view
    middle = (low + high) / 2
    to_origin = Matrix.Translation((-middle.x, -middle.y, -low.z))
    end_x = length / 2 + gap + width / 2
    for obj in parts:
        matrix = obj.matrix_world.copy()
        obj.matrix_world = to_origin @ matrix
        end = obj.copy()                              # turned so its +X end faces the camera
        bpy.context.collection.objects.link(end)
        end.matrix_world = Matrix.Translation((end_x, 0, 0)) @ Matrix.Rotation(math.radians(-90), 4, "Z") @ to_origin @ matrix

    ink = bpy.data.materials.new("ink")
    ink.use_nodes = True
    emit = ink.node_tree.nodes.new("ShaderNodeEmission")
    emit.inputs["Color"].default_value = (0.01, 0.01, 0.01, 1)
    ink.node_tree.links.new(emit.outputs[0], ink.node_tree.nodes["Material Output"].inputs["Surface"])

    def line(x1, z1, x2, z2):
        thick = 0.0022 * span
        mesh = bpy.data.meshes.new("line")
        across = Vector((-(z2 - z1), 0, x2 - x1)).normalized() * thick / 2
        a, b = Vector((x1, 0, z1)), Vector((x2, 0, z2))
        mesh.from_pydata([a - across, b - across, b + across, a + across], [], [(0, 1, 2, 3)])
        mesh.materials.append(ink)
        bpy.context.collection.objects.link(bpy.data.objects.new("line", mesh))

    def label(words, x, z, upright=False):
        curve = bpy.data.curves.new("label", "FONT")
        curve.body, curve.size = words, text
        curve.align_x, curve.align_y = "CENTER", "CENTER"
        curve.materials.append(ink)
        obj = bpy.data.objects.new("label", curve)
        obj.location = (x, 0, z)
        obj.rotation_euler = (math.radians(90), math.radians(-90) if upright else 0, 0)
        bpy.context.collection.objects.link(obj)

    tick, below = 0.012 * span, -0.035 * span
    for centre, across, words in ((0, length, f"Length {size['length']:.0f} mm"), (end_x, width, f"Width {size['width']:.0f} mm")):
        left, right = centre - across / 2, centre + across / 2
        line(left, below, right, below)
        for x in (left, right):
            line(x, below - tick, x, below + tick)
        label(words, centre, below - 1.2 * text)
    beside = -length / 2 - 0.035 * span
    line(beside, 0, beside, height)
    for z in (0, height):
        line(beside - tick, z, beside + tick, z)
    label(f"Height {size['height']:.0f} mm", beside - 1.2 * text, height / 2, upright=True)

    left = -length / 2 - pad
    right = end_x + max(width / 2 + pad / 2, 5 * text)
    bottom = below - 3 * text
    top = max(height + pad / 2, height / 2 + 5 * text)      # a flat model's height label sticks out above it
    bottom = min(bottom, height / 2 - 5 * text)
    wide, tall = right - left, top - bottom
    camera = bpy.data.cameras.new("camera")
    camera.type, camera.ortho_scale = "ORTHO", max(wide, tall)
    camera.clip_start, camera.clip_end = 0.001, span * 100
    obj = bpy.data.objects.new("camera", camera)
    obj.location = ((left + right) / 2, -span * 10, (bottom + top) / 2)
    obj.rotation_euler = (math.radians(90), 0, 0)
    bpy.context.collection.objects.link(obj)

    sun = bpy.data.lights.new("sun", "SUN")
    sun.energy = 2.0
    lamp = bpy.data.objects.new("sun", sun)
    lamp.rotation_euler = (math.radians(45), 0, math.radians(-30))
    bpy.context.collection.objects.link(lamp)

    scene = bpy.context.scene
    scene.camera = obj
    scene.world = bpy.data.worlds.new("paper")
    scene.world.use_nodes = True
    nodes, links = scene.world.node_tree.nodes, scene.world.node_tree.links
    fill, paper = nodes["Background"], nodes.new("ShaderNodeBackground")
    fill.inputs["Color"].default_value, fill.inputs["Strength"].default_value = (1, 1, 1, 1), 0.5
    paper.inputs["Color"].default_value = (1, 1, 1, 1)
    seen, mix = nodes.new("ShaderNodeLightPath"), nodes.new("ShaderNodeMixShader")
    links.new(seen.outputs["Is Camera Ray"], mix.inputs[0])
    links.new(fill.outputs[0], mix.inputs[1])
    links.new(paper.outputs[0], mix.inputs[2])
    links.new(mix.outputs[0], nodes["World Output"].inputs["Surface"])
    scene.render.resolution_x = 1600
    scene.render.resolution_y = max(1, round(1600 * tall / wide))


def studio_picture(spec, low, high):
    """The model as posed and lit in JointLab."""
    size = max(high - low)

    bpy.ops.mesh.primitive_plane_add(size=size * 40, location=((low.x + high.x) / 2, (low.y + high.y) / 2, low.z))
    floor = material(None)
    floor.node_tree.nodes["Principled BSDF"].inputs["Base Color"].default_value = (0.18, 0.18, 0.18, 1)
    bpy.context.object.data.materials.append(floor)

    add_lights(spec, size)
    add_camera(spec["camera"])
    scene = bpy.context.scene
    scene.world = bpy.data.worlds.new("fill")
    scene.world.use_nodes = True
    background = scene.world.node_tree.nodes["Background"]
    background.inputs["Color"].default_value = (1, 1, 1, 1)
    background.inputs["Strength"].default_value = AMBIENT * spec["ambient"]
    scene.render.resolution_x, scene.render.resolution_y = 1200, 800


def main():
    args = argparse.ArgumentParser()
    args.add_argument("folder", type=Path)
    args.add_argument("out", type=Path)
    args.add_argument("--samples", type=int, default=128)
    args.add_argument("--blend", type=Path)
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else sys.argv[1:]
    from_forge = argv[0].endswith(".spec.json") if argv else False
    if from_forge:                  # Forge's runner passes a spec file, then this script's folder
        job = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
        argv = [job["folder"], job["out"], "--samples", str(job["samples"])]
    opts = args.parse_args(argv)

    spec, model = load(opts.folder)
    bpy.ops.wm.read_factory_settings(use_empty=True)
    low, high = add_parts(spec, model)
    if "size" in spec:
        size_sheet(spec, [o for o in bpy.context.scene.objects if o.type == "MESH"], low, high)
    else:
        studio_picture(spec, low, high)
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.samples = opts.samples
    scene.view_settings.view_transform = "Standard"
    scene.render.filepath = str(opts.out.resolve())
    if opts.blend:
        bpy.ops.wm.save_as_mainfile(filepath=str(opts.blend.resolve()))
    bpy.ops.render.render(write_still=True)
    if from_forge:
        print("FORGE_RESULT:" + json.dumps({"ok": True}), flush=True)


if __name__ == "__main__":
    main()
