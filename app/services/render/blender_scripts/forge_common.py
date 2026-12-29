"""Shared by Forge's Blender scripts (build_scene.py, read_scene.py, render_scene.py). Runs INSIDE Blender; found through the scripts folder that
Forge passes as the last argument after `--`, so it does not depend on Blender setting __file__ (D62, D63). Verified in Blender 5.0.1 only."""
import json
import sys

import bpy

RESULT_TAG = "FORGE_RESULT:"
PROGRESS_TAG = "FORGE_PROGRESS:"
warnings = []


def warn(msg):
    if msg not in warnings:
        warnings.append(msg)


def args_after_dashes():
    argv = sys.argv
    return argv[argv.index("--") + 1:] if "--" in argv else []


def progress(**kw):
    print(PROGRESS_TAG + json.dumps(kw))
    sys.stdout.flush()


def set_input(node, name, value):
    sock = node.inputs.get(name)
    if sock is None:
        warn("Principled BSDF has no input named '%s' in this Blender; left at its default" % name)
        return
    try:
        sock.default_value = value
    except Exception as exc:  # a changed socket type should not stop the scene being built
        warn("could not set '%s': %s" % (name, exc))


def fill_material(mat, recipe):
    """(Re)build a material's nodes from a Forge recipe: a Principled BSDF, and a Volume Absorption node when the recipe has one."""
    if getattr(mat, "node_tree", None) is None:
        mat.use_nodes = True                           # older Blender; in 5.x materials always have a node tree
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    out.location = (300, 0)
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (0, 0)
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])
    for key, value in (recipe.get("inputs") or {}).items():
        set_input(bsdf, key, tuple(value) if isinstance(value, list) else value)
    vol = recipe.get("volume")
    if vol and vol.get("absorption_density_per_mm"):
        node = nt.nodes.new("ShaderNodeVolumeAbsorption")
        node.location = (0, -300)
        col = list(vol.get("colour_linear") or [0.5, 0.5, 0.5])[:3] + [1.0]
        node.inputs["Color"].default_value = col
        node.inputs["Density"].default_value = float(vol["absorption_density_per_mm"])
        nt.links.new(node.outputs["Volume"], out.inputs["Volume"])
    disp = (recipe.get("display") or {}).get("srgb")
    if disp:                                           # the colour the viewport shows before rendering
        mat.diffuse_color = [c / 255.0 for c in disp] + [1.0]
    mat["forge_material_source"] = recipe.get("forge_source", "")
    mat["forge_recipe"] = json.dumps({k: recipe.get(k) for k in ("version", "generator", "finish", "sources")})
    return mat


def make_material(name, recipe):
    return fill_material(bpy.data.materials.new(name), recipe)
