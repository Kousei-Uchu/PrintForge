"""Forge Bridge: a Blender add-on for the scenes Forge builds (D89).

Install: Blender > Edit > Preferences > Add-ons > Install from Disk... > this file (Forge also serves it at /api/blender-addon). Open a Forge scene
(the 'Open in Blender' button in Forge), then use the Forge tab in the 3D viewport's sidebar (N).

  Pose     select the posing skeleton, turn its bones in Pose mode (or use the sliders), rest pose.
  Camera   add a camera framed on the figure (three-quarter, front, side, top, close) or from the current view.
  Lights   one-click light set-ups; Forge's renders use the lights named 'Forge light ...' instead of its plain studio set.
  Sync     saves the .blend and asks Forge to read it back: cameras, and the pose under a name you give (Forge must be running).

Written against Blender 4.x/5.x names; not run in Blender yet. It only talks to Forge at the address in its preferences (default http://127.0.0.1:8765)."""
bl_info = {"name": "Forge Bridge", "author": "Forge", "version": (1, 0, 0), "blender": (4, 0, 0), "location": "3D Viewport > Sidebar > Forge",
           "description": "Pose, camera and light helpers for scenes built by Forge", "category": "3D View"}

import json
import math
import urllib.error
import urllib.request

import bpy
from bpy.props import EnumProperty, StringProperty
from mathutils import Vector


class ForgePrefs(bpy.types.AddonPreferences):
    bl_idname = __name__
    url: StringProperty(name="Forge address", default="http://127.0.0.1:8765")

    def draw(self, context):
        self.layout.prop(self, "url")


def forge_url(context):
    try:
        return context.preferences.addons[__name__].preferences.url.rstrip("/")
    except Exception:
        return "http://127.0.0.1:8765"


def forge_parts():
    return [o for o in bpy.data.objects if o.type == "MESH" and "forge_part_id" in o.keys()]


def figure_box():
    pts = [o.matrix_world @ Vector(c) for o in forge_parts() for c in o.bound_box]
    if not pts:
        return None
    lo = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    hi = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    return lo, hi


def rigs():
    return [o for o in bpy.data.objects if o.type == "ARMATURE" and o.get("forge_rig")]


def clear_named(prefix, kind):
    for o in [o for o in bpy.data.objects if o.type == kind and o.name.startswith(prefix)]:
        bpy.data.objects.remove(o, do_unlink=True)


class FORGE_OT_select_rig(bpy.types.Operator):
    bl_idname, bl_label, bl_description = "forge.select_rig", "Pose the figure", "Select the posing skeleton and enter Pose mode"

    def execute(self, context):
        rs = rigs()
        if not rs:
            self.report({"WARNING"}, "This scene has no Forge posing skeleton (rebuild the scene in Forge)")
            return {"CANCELLED"}
        if context.object and context.object.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        for o in context.selected_objects:
            o.select_set(False)
        ao = rs[0]
        ao.select_set(True)
        context.view_layer.objects.active = ao
        bpy.ops.object.mode_set(mode="POSE")
        return {"FINISHED"}


class FORGE_OT_rest_pose(bpy.types.Operator):
    bl_idname, bl_label, bl_description = "forge.rest_pose", "Rest pose", "Put every joint back at 0 (the file's own assembled position)"

    def execute(self, context):
        for ao in rigs():
            for pb in ao.pose.bones:
                pb.rotation_mode = "XYZ"
                pb.rotation_euler = (0.0, 0.0, 0.0)
        for e in bpy.data.objects:
            if e.type == "EMPTY" and ("forge_joint_id" in e.keys() or "forge_connection_id" in e.keys()) and "forge_rig_bone" not in e.keys():
                e.rotation_mode = "XYZ"
                e.rotation_euler = (0.0, 0.0, 0.0)
        context.view_layer.update()
        return {"FINISHED"}


CAMERAS = {"THREE_QUARTER": ((-1.0, -1.2, 0.7), "Three-quarter"), "FRONT": ((0.0, -1.0, 0.25), "Front"), "SIDE": ((1.0, 0.0, 0.25), "Side"),
           "TOP": ((0.0, -0.15, 1.0), "Top"), "CLOSE": ((-0.7, -0.9, 0.45), "Close")}


class FORGE_OT_camera(bpy.types.Operator):
    bl_idname, bl_label, bl_description = "forge.camera", "Add camera", "Add a camera framed on the figure and make it the scene camera"
    preset: EnumProperty(items=[(k, v[1], "") for k, v in CAMERAS.items()], default="THREE_QUARTER")

    def execute(self, context):
        box = figure_box()
        if box is None:
            self.report({"WARNING"}, "No Forge parts in this scene")
            return {"CANCELLED"}
        lo, hi = box
        centre, r = (lo + hi) / 2, max((hi - lo).length / 2, 1.0)
        direction, label = CAMERAS[self.preset]
        name = "Forge camera %s" % label
        clear_named(name, "CAMERA")
        cam = bpy.data.cameras.new(name)
        cam.lens = 85.0 if self.preset != "CLOSE" else 120.0
        if self.preset == "TOP":
            cam.lens = 70.0
        dist = r / math.tan(math.radians(cam.angle / 2)) * (1.15 if self.preset != "CLOSE" else 0.6)
        co = bpy.data.objects.new(name, cam)
        context.scene.collection.objects.link(co)
        co.location = centre + Vector(direction).normalized() * dist
        co.rotation_euler = (centre - co.location).to_track_quat("-Z", "Y").to_euler()
        cam.clip_end = max(cam.clip_end, dist * 4)
        context.scene.camera = co
        return {"FINISHED"}


class FORGE_OT_camera_from_view(bpy.types.Operator):
    bl_idname, bl_label, bl_description = "forge.camera_from_view", "Camera from this view", "Add a camera that matches the 3D view you are looking through"

    @classmethod
    def poll(cls, context):
        return context.space_data is not None and context.space_data.type == "VIEW_3D"

    def execute(self, context):
        cam = bpy.data.cameras.new("Forge camera view")
        co = bpy.data.objects.new("Forge camera view", cam)
        context.scene.collection.objects.link(co)
        context.scene.camera = co
        cam.lens = context.space_data.lens
        cam.clip_end = max(cam.clip_end, context.space_data.clip_end)
        bpy.ops.view3d.camera_to_view()
        return {"FINISHED"}


LIGHT_SETS = {"THREE_POINT": ("Three-point", (("key", (-1.0, -1.2, 1.4), 1.0, 1.6), ("fill", (1.4, -0.8, 0.7), 0.35, 2.0), ("rim", (0.3, 1.5, 1.0), 0.6, 1.2))),
              "SOFT_TOP": ("Soft top", (("top", (0.0, -0.2, 2.0), 1.0, 3.0), ("fill", (0.0, -1.5, 0.4), 0.25, 2.5))),
              "RIM": ("Rim and key", (("key", (-1.0, -1.0, 1.0), 0.7, 1.4), ("rim left", (-1.2, 1.2, 0.8), 1.0, 0.9), ("rim right", (1.2, 1.2, 0.8), 1.0, 0.9))),
              "FLAT": ("Flat catalogue", (("left", (-1.5, -1.0, 0.8), 0.6, 2.4), ("right", (1.5, -1.0, 0.8), 0.6, 2.4), ("top", (0.0, 0.0, 2.0), 0.4, 2.4)))}


class FORGE_OT_lights(bpy.types.Operator):
    bl_idname, bl_label, bl_description = "forge.lights", "Add lights", "Replace the Forge lights with this set-up, sized to the figure"
    preset: EnumProperty(items=[(k, v[0], "") for k, v in LIGHT_SETS.items()], default="THREE_POINT")

    def execute(self, context):
        box = figure_box()
        if box is None:
            self.report({"WARNING"}, "No Forge parts in this scene")
            return {"CANCELLED"}
        lo, hi = box
        centre, r = (lo + hi) / 2, max((hi - lo).length / 2, 1.0)
        clear_named("Forge light", "LIGHT")
        for name, direction, power, size in LIGHT_SETS[self.preset][1]:
            ld = bpy.data.lights.new("Forge light %s" % name, "AREA")
            ld.shape = "DISK"
            ld.size = r * size
            ld.energy = power * 1000.0 * (r / 10.0) ** 2 * 8.0          # the same scaling Forge's studio set uses: a small and a large model look alike
            lo_ = bpy.data.objects.new("Forge light %s" % name, ld)
            context.scene.collection.objects.link(lo_)
            lo_.location = centre + Vector(direction).normalized() * r * 3.2
            lo_.rotation_euler = (centre - lo_.location).to_track_quat("-Z", "Y").to_euler()
        return {"FINISHED"}


class FORGE_OT_remove_lights(bpy.types.Operator):
    bl_idname, bl_label, bl_description = "forge.remove_lights", "Remove Forge lights", "Go back to Forge's plain studio lighting for renders"

    def execute(self, context):
        clear_named("Forge light", "LIGHT")
        return {"FINISHED"}


class FORGE_OT_sync(bpy.types.Operator):
    bl_idname, bl_label, bl_description = "forge.sync", "Save and send to Forge", "Save the .blend and have Forge read back its cameras and pose"

    def execute(self, context):
        pid = context.scene.get("forge_product_id")
        if pid is None:
            self.report({"ERROR"}, "This is not a scene built by Forge")
            return {"CANCELLED"}
        if not bpy.data.filepath:
            self.report({"ERROR"}, "Save the scene first (it should be the one Forge opened)")
            return {"CANCELLED"}
        bpy.ops.wm.save_mainfile()
        name = (context.scene.forge_pose_name or "").strip()
        req = urllib.request.Request("%s/api/products/%d/render-scene/read-back" % (forge_url(context), int(pid)), method="POST",
                                     data=json.dumps({"pose_name": name or None}).encode(), headers={"Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=10).read()
        except urllib.error.HTTPError as exc:
            self.report({"ERROR"}, "Forge refused: %s" % exc.read().decode(errors="replace")[:200])
            return {"CANCELLED"}
        except Exception as exc:
            self.report({"ERROR"}, "Could not reach Forge at %s (%s)" % (forge_url(context), exc))
            return {"CANCELLED"}
        self.report({"INFO"}, "Saved; Forge is reading the cameras%s" % (" and saving the pose '%s'" % name if name else ""))
        return {"FINISHED"}


class FORGE_PT_panel(bpy.types.Panel):
    bl_label, bl_idname = "Forge", "FORGE_PT_panel"
    bl_space_type, bl_region_type, bl_category = "VIEW_3D", "UI", "Forge"

    def draw(self, context):
        lay, sc = self.layout, context.scene
        if sc.get("forge_product_id") is None:
            lay.label(text="Not a Forge scene", icon="INFO")
            return
        lay.label(text="Product %s" % sc["forge_product_id"])
        b = lay.box()
        b.label(text="Pose")
        b.operator("forge.select_rig", icon="ARMATURE_DATA")
        b.operator("forge.rest_pose", icon="LOOP_BACK")
        ao = context.object
        if ao is not None and ao.type == "ARMATURE" and ao.get("forge_rig") and ao.mode == "POSE":
            for pb in ao.pose.bones:
                col = b.column(align=True)
                col.label(text=pb.name)
                col.prop(pb, "rotation_euler", text="")
        b = lay.box()
        b.label(text="Camera")
        for k, v in CAMERAS.items():
            b.operator("forge.camera", text=v[1]).preset = k
        b.operator("forge.camera_from_view", icon="VIEW_CAMERA")
        b = lay.box()
        b.label(text="Lights")
        for k, v in LIGHT_SETS.items():
            b.operator("forge.lights", text=v[0]).preset = k
        b.operator("forge.remove_lights", icon="X")
        b = lay.box()
        b.label(text="Forge")
        b.prop(sc, "forge_pose_name", text="Pose name")
        b.operator("forge.sync", icon="EXPORT")


CLASSES = (ForgePrefs, FORGE_OT_select_rig, FORGE_OT_rest_pose, FORGE_OT_camera, FORGE_OT_camera_from_view, FORGE_OT_lights, FORGE_OT_remove_lights,
           FORGE_OT_sync, FORGE_PT_panel)


def register():
    bpy.types.Scene.forge_pose_name = StringProperty(name="Pose name", default="")
    for c in CLASSES:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
    del bpy.types.Scene.forge_pose_name


if __name__ == "__main__":
    register()
