"""Shared by Forge's Blender scripts (build_scene.py, read_scene.py, render_scene.py). Runs INSIDE Blender; found through the scripts folder that
Forge passes as the last argument after `--`, so it does not depend on Blender setting __file__ (D62, D63). Verified in Blender 5.0.1 only."""
import json
import math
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


def joint_empties():
    return [o for o in bpy.data.objects if o.type == "EMPTY" and "forge_joint_id" in o.keys()]


def rig_bone(e):
    """The pose bone of the control skeleton that drives this joint empty (D88), or None when the scene has none."""
    an, bn = e.get("forge_rig_armature"), e.get("forge_rig_bone")
    ao = bpy.data.objects.get(an) if an else None
    return ao.pose.bones.get(bn) if (ao is not None and ao.pose is not None and bn) else None


def _turn(e):
    """The thing whose rotation is the joint's value: its bone when there is a skeleton, else the empty itself."""
    b = rig_bone(e)
    if b is not None:
        b.rotation_mode = "XYZ"
        return b
    e.rotation_mode = "XYZ"
    return e


def apply_pose(values):
    """Put every Forge joint at rest, then set the given values: {joint id: degrees} for a hinge, {joint id: [x, y, z]} for a ball joint (X, then Y,
    then Z in the object's own axes, the same order Forge's movement preview uses). Returns the joint ids that were not found in the scene."""
    by_id = {str(e["forge_joint_id"]): e for e in joint_empties()}
    for e in by_id.values():
        _turn(e).rotation_euler = (0.0, 0.0, 0.0)
    missing = []
    for jid, v in (values or {}).items():
        e = by_id.get(str(jid))
        if e is None:
            missing.append(jid)
            continue
        if e["forge_joint_kind"] == "revolute":
            _turn(e).rotation_euler = (0.0, 0.0, math.radians(float(v)))
        else:
            x, y, z = [math.radians(float(a)) for a in v]
            _turn(e).rotation_euler = (x, y, z)
    bpy.context.view_layer.update()
    return missing


def read_pose():
    """The joints' current values in the units apply_pose takes."""
    out = []
    for e in joint_empties():
        kind = e["forge_joint_kind"]
        r = _turn(e).rotation_euler
        if kind == "revolute":
            if abs(r.x) > 1e-4 or abs(r.y) > 1e-4:
                warn("joint %s was turned off its axis in Blender; only the turn about the axis is kept" % e["forge_joint_id"])
            value = math.degrees(r.z)
        else:
            value = [math.degrees(r.x), math.degrees(r.y), math.degrees(r.z)]
        out.append({"joint_id": int(e["forge_joint_id"]), "kind": kind, "value": value})
    return out
