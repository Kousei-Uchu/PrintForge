"""Forge Bridge: a Blender add-on for the scenes Forge builds (D89).

Install: Blender > Edit > Preferences > Add-ons > Install from Disk... > this file (Forge also serves it at /api/blender-addon). Open a Forge scene
(the 'Open in Blender' button in Forge), then use the Forge tab in the 3D viewport's sidebar (N).

  Camera   add a camera framed on the figure (three-quarter, front, side, top, close) or from the current view.
  Lights   one-click light set-ups; Forge's renders use the lights named 'Forge light ...' instead of its plain studio set.
  Sync     saves the .blend and asks Forge to read it back: cameras (Forge must be running).

Written against Blender 4.x/5.x names; not run in Blender yet. It only talks to Forge at the address in its preferences (default http://127.0.0.1:8765)."""
bl_info = {"name": "Forge Bridge", "author": "Forge", "version": (1, 0, 0), "blender": (4, 0, 0), "location": "3D Viewport > Sidebar > Forge",
           "description": "Camera and light helpers for scenes built by Forge", "category": "3D View"}

import json
import math
import urllib.error
import urllib.request

import bpy
from bpy.props import EnumProperty, StringProperty
from mathutils import Matrix, Vector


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


def clear_named(prefix, kind):
    for o in [o for o in bpy.data.objects if o.type == kind and o.name.startswith(prefix)]:
        bpy.data.objects.remove(o, do_unlink=True)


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
    bl_idname, bl_label, bl_description = "forge.sync", "Save and send to Forge", "Save the .blend and have Forge read back its cameras"

    def execute(self, context):
        pid = context.scene.get("forge_product_id")
        if pid is None:
            self.report({"ERROR"}, "This is not a scene built by Forge")
            return {"CANCELLED"}
        if not bpy.data.filepath:
            self.report({"ERROR"}, "Save the scene first (it should be the one Forge opened)")
            return {"CANCELLED"}
        bpy.ops.wm.save_mainfile()
        req = urllib.request.Request("%s/api/products/%d/render-scene/read-back" % (forge_url(context), int(pid)), method="POST",
                                     data=b"{}", headers={"Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=10).read()
        except urllib.error.HTTPError as exc:
            self.report({"ERROR"}, "Forge refused: %s" % exc.read().decode(errors="replace")[:200])
            return {"CANCELLED"}
        except Exception as exc:
            self.report({"ERROR"}, "Could not reach Forge at %s (%s)" % (forge_url(context), exc))
            return {"CANCELLED"}
        self.report({"INFO"}, "Saved; Forge is reading the cameras")
        return {"FINISHED"}


# --- Live preview (Assisted view -> Blender) --------------------------------------------------------------------------------------
# Forge's web UI publishes the current Assisted preview state; this polls and rebuilds it in Blender.

_LIVE = {"running": False, "version": -1, "asset_id": None, "object_names": []}


def _forge_get_json(context, path):
    req = urllib.request.Request(forge_url(context) + path, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode("utf-8"))


def _forge_get_bytes(context, path):
    req = urllib.request.Request(forge_url(context) + path)
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def _forge_post_json(context, path, payload):
    req = urllib.request.Request(forge_url(context) + path, method="POST",
                                 data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode("utf-8"))


def _decode_fmsh(buf):
    import struct
    if buf[:4] != b"FMSH":
        raise ValueError("not a Forge mesh blob")
    hl = struct.unpack_from("<I", buf, 4)[0]
    head = json.loads(buf[8:8 + hl].decode("utf-8"))
    base = 8 + hl
    meshes = {}
    for m in head.get("meshes", []):
        n = int(m["tris"])
        pos_off = base + int(m["pos"])
        col_off = base + int(m["col"])
        # positions: float32, n*9
        import array
        pos = array.array("f")
        pos.frombytes(buf[pos_off:pos_off + n * 9 * 4])
        fil = list(buf[col_off:col_off + n])
        meshes[int(m["object_id"])] = {"tris": n, "pos": pos, "fil": fil}
    return meshes


def _hex_to_rgba(hexstr, alpha=1.0):
    h = (hexstr or "").lstrip("#")
    if len(h) != 6:
        return (0.62, 0.62, 0.66, alpha)
    return (int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0, int(h[4:6], 16) / 255.0, alpha)


def _ensure_collection(name):
    col = bpy.data.collections.get(name)
    if col is None:
        col = bpy.data.collections.new(name)
        bpy.context.scene.collection.children.link(col)
    return col


def _clear_live():
    col = bpy.data.collections.get("Forge Live Preview")
    if col is not None:
        for o in list(col.objects):
            bpy.data.objects.remove(o, do_unlink=True)
    for name in list(_LIVE["object_names"]):
        o = bpy.data.objects.get(name)
        if o is not None:
            bpy.data.objects.remove(o, do_unlink=True)
    _LIVE["object_names"] = []


def _matrix_from_row_major(m):
    # Forge instance matrix is a 4x4 row-major list (16 values).
    return Matrix(((m[0], m[1], m[2], m[3]),
                   (m[4], m[5], m[6], m[7]),
                   (m[8], m[9], m[10], m[11]),
                   (m[12], m[13], m[14], m[15])))




def _apply_live_preview(context, payload):
    import math
    asset_id = payload.get("asset_id")
    scene = payload.get("scene") or {}
    objects = scene.get("objects") or []
    instances = scene.get("instances") or []
    selected = set(payload.get("selected") or [])
    colours = payload.get("colours") or {}
    palette = payload.get("palette") or {}

    # figure out which representative object ids to fetch (grouping shares meshes)
    grouping = scene.get("grouping") or {}
    groups = grouping.get("groups") or []
    rep_of = {}
    for o in objects:
        oid = o.get("object_id")
        rep = oid
        for g in groups:
            ids = g.get("object_ids") or []
            if oid in ids:
                rep = ids[0]
                break
        rep_of[oid] = rep

    # Load ALL plates as separate areas.
    wanted_instances = list(instances)
    wanted_rep_ids = sorted({rep_of.get(i.get("object_id"), i.get("object_id")) for i in wanted_instances})
    if not wanted_rep_ids:
        _clear_live()
        return 0

    blob = _forge_get_bytes(context, "/api/assisted/assets/%s/meshes?ids=%s" % (asset_id, ",".join(str(i) for i in wanted_rep_ids)))
    meshes = _decode_fmsh(blob)

    _clear_live()
    col = _ensure_collection("Forge Live Preview")
    try:
        col.hide_viewport = False
        col.hide_render = False
    except Exception:
        pass

    # Precompute per-instance world bounds to lay out plates.
    def mat_vec(m, x, y, z):
        return (m[0]*x + m[1]*y + m[2]*z + m[3], m[4]*x + m[5]*y + m[6]*z + m[7], m[8]*x + m[9]*y + m[10]*z + m[11])

    inst_info = []
    for inst in wanted_instances:
        oid = inst.get("object_id")
        rep = rep_of.get(oid, oid)
        md = meshes.get(rep)
        if md is None:
            continue
        pos = md["pos"]
        if len(pos) >= 3:
            xs = pos[0::3]; ys = pos[1::3]; zs = pos[2::3]
            lo = (min(xs), min(ys), min(zs)); hi = (max(xs), max(ys), max(zs))
        else:
            lo = (0.0, 0.0, 0.0); hi = (0.0, 0.0, 0.0)
        m = inst.get("matrix") or [1,0,0,0,0,1,0,0,0,0,1,0,0,0,0,1]
        corners = [mat_vec(m, x, y, z) for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])]
        wlo = (min(c[0] for c in corners), min(c[1] for c in corners), min(c[2] for c in corners))
        whi = (max(c[0] for c in corners), max(c[1] for c in corners), max(c[2] for c in corners))
        inst_info.append({"inst": inst, "oid": oid, "rep": rep, "mesh": md, "m": m, "wlo": wlo, "whi": whi, "plate": inst.get("plate")})

    plates = []
    for it in inst_info:
        p = it["plate"]
        if p not in plates:
            plates.append(p)
    plates = sorted(plates, key=lambda x: (999999 if x is None else x))

    plate_bounds = {}
    for p in plates:
        pts = [it for it in inst_info if it["plate"] == p]
        if not pts:
            continue
        lo = (min(it["wlo"][0] for it in pts), min(it["wlo"][1] for it in pts), min(it["wlo"][2] for it in pts))
        hi = (max(it["whi"][0] for it in pts), max(it["whi"][1] for it in pts), max(it["whi"][2] for it in pts))
        plate_bounds[p] = (lo, hi)

    # Lay plates out along X with a gap, centre the whole layout around origin.
    plate_offset = {}
    cursor_x = 0.0
    all_lo = [1e30, 1e30, 1e30]
    all_hi = [-1e30, -1e30, -1e30]
    for p in plates:
        b = plate_bounds.get(p)
        if not b:
            plate_offset[p] = (0.0, 0.0, 0.0)
            continue
        lo, hi = b
        size_x = max(1.0, hi[0] - lo[0])
        ox = cursor_x - lo[0]
        oy = - (lo[1] + hi[1]) / 2.0
        oz = - lo[2]
        plate_offset[p] = (ox, oy, oz)
        all_lo[0] = min(all_lo[0], lo[0] + ox); all_hi[0] = max(all_hi[0], hi[0] + ox)
        all_lo[1] = min(all_lo[1], lo[1] + oy); all_hi[1] = max(all_hi[1], hi[1] + oy)
        all_lo[2] = min(all_lo[2], lo[2] + oz); all_hi[2] = max(all_hi[2], hi[2] + oz)
        cursor_x = hi[0] + ox + max(20.0, size_x * 0.15)

    if all_lo[0] > 1e20:
        all_lo = [0.0, 0.0, 0.0]; all_hi = [0.0, 0.0, 0.0]
    center = ((all_lo[0] + all_hi[0]) / 2.0, (all_lo[1] + all_hi[1]) / 2.0, 0.0)  # keep Z base at 0

    # Scale mm to a comfortable Blender preview size (0.01 = 100mm becomes 1.0 unit)
    SCALE = 0.01

    made = 0
    for it in inst_info:
        inst = it["inst"]; oid = it["oid"]; md = it["mesh"]; m = it["m"]; plate = it["plate"]
        pos = md["pos"]
        tris = md["tris"]
        if tris <= 0:
            continue

        name = "ForgePreview_p%s_%s_%s" % (plate, oid, inst.get("instance_index", made))
        me = bpy.data.meshes.new(name + "_mesh")
        me.vertices.add(tris * 3)
        try:
            me.vertices.foreach_set("co", pos)
            loops = list(range(tris * 3))
            me.loops.add(tris * 3)
            me.loops.foreach_set("vertex_index", loops)
            me.polygons.add(tris)
            me.polygons.foreach_set("loop_start", [i * 3 for i in range(tris)])
            me.polygons.foreach_set("loop_total", [3] * tris)
        except Exception:
            verts = [(pos[i], pos[i + 1], pos[i + 2]) for i in range(0, len(pos), 3)]
            faces = [(i, i + 1, i + 2) for i in range(0, len(verts), 3)]
            me.from_pydata(verts, [], faces)
        me.update(calc_edges=False)

        base_hex = colours.get(str(oid)) or colours.get(oid)
        if not base_hex:
            def_fil = None
            for o in objects:
                if o.get("object_id") == oid:
                    def_fil = o.get("default_filament")
                    break
            if def_fil is not None:
                base_hex = palette.get(str(def_fil)) or palette.get(def_fil)
        rgba = _hex_to_rgba(base_hex, 1.0)
        if oid in selected or str(oid) in {str(x) for x in selected}:
            rgba = (min(1.0, rgba[0] * 0.7 + 0.2), min(1.0, rgba[1] * 0.7 + 0.35), min(1.0, rgba[2] * 0.7 + 0.85), 1.0)

        mat_name = "ForgePreview_%s_%s" % (oid, inst.get("instance_index", made))
        mat = bpy.data.materials.get(mat_name)
        if mat is None:
            mat = bpy.data.materials.new(mat_name)
            mat.use_nodes = True
        bsdf = mat.node_tree.nodes.get("Principled BSDF") if mat.use_nodes and mat.node_tree else None
        if bsdf:
            bsdf.inputs["Base Color"].default_value = rgba
            if "Roughness" in bsdf.inputs:
                bsdf.inputs["Roughness"].default_value = 0.45
        if me.materials:
            me.materials[0] = mat
        else:
            me.materials.append(mat)

        obj = bpy.data.objects.new(name, me)
        col.objects.link(obj)
        try:
            mw = _matrix_from_row_major(m)
            off = plate_offset.get(plate, (0.0, 0.0, 0.0))
            t = Matrix.Translation((-center[0] + off[0], -center[1] + off[1], -center[2] + off[2]))
            s = Matrix.Diagonal((SCALE, SCALE, SCALE, 1.0))
            obj.matrix_world = s @ t @ mw
        except Exception:
            obj.scale = (SCALE, SCALE, SCALE)
        obj["forge_preview"] = True
        obj["forge_object_id"] = oid
        obj["forge_plate"] = plate if plate is not None else -1
        _LIVE["object_names"].append(obj.name)
        made += 1

    # Frame view
    try:
        for area in context.screen.areas:
            if area.type == 'VIEW_3D':
                for space in area.spaces:
                    if space.type == 'VIEW_3D':
                        space.clip_end = max(space.clip_end, 10000.0)
                for region in area.regions:
                    if region.type == 'WINDOW':
                        try:
                            with context.temp_override(area=area, region=region):
                                bpy.ops.view3d.view_all(use_all_regions=False)
                        except Exception:
                            pass
                        break
    except Exception:
        pass

    _LIVE["asset_id"] = asset_id
    _LIVE["product_id"] = payload.get("product_id")
    return made


class FORGE_OT_live_preview(bpy.types.Operator):
    bl_idname = "forge.live_preview"
    bl_label = "Live preview from Forge"
    bl_description = "Poll Forge for the current Assisted preview and rebuild it in Blender (keeps updating while running)"

    _timer = None

    def _poll(self, context):
        try:
            payload = _forge_get_json(context, "/api/assisted/preview")
        except Exception as exc:
            self.report({"WARNING"}, "Forge preview not reachable: %s" % exc)
            return
        if not payload or payload.get("empty"):
            return
        ver = payload.get("version")
        if ver == _LIVE.get("version"):
            return
        try:
            n = _apply_live_preview(context, payload)
            _LIVE["version"] = ver
            print("[Forge] preview updated:", n, "objects, version", ver)
        except Exception as exc:
            print("[Forge] preview update failed:", exc)

    def modal(self, context, event):
        if not _LIVE.get("running"):
            self.cancel(context)
            return {"CANCELLED"}
        if event.type == 'TIMER':
            self._poll(context)
        return {'PASS_THROUGH'}

    def execute(self, context):
        if _LIVE.get("running"):
            _LIVE["running"] = False
            return {'FINISHED'}
        _LIVE["running"] = True
        _LIVE["version"] = -1
        wm = context.window_manager
        self._timer = wm.event_timer_add(1.0, window=context.window)
        wm.modal_handler_add(self)
        self.report({"INFO"}, "Forge live preview started (polling %s)" % forge_url(context))
        return {'RUNNING_MODAL'}

    def cancel(self, context):
        wm = context.window_manager
        if self._timer is not None:
            try:
                wm.event_timer_remove(self._timer)
            except Exception:
                pass
            self._timer = None
        _LIVE["running"] = False


class FORGE_OT_live_preview_once(bpy.types.Operator):
    bl_idname = "forge.live_preview_once"
    bl_label = "Fetch preview once"
    bl_description = "Fetch the current Assisted preview from Forge once"

    def execute(self, context):
        try:
            payload = _forge_get_json(context, "/api/assisted/preview")
        except Exception as exc:
            self.report({"ERROR"}, "Forge preview not reachable: %s" % exc)
            return {"CANCELLED"}
        if not payload or payload.get("empty"):
            self.report({"WARNING"}, "No live preview in Forge. Open a product in Assisted view first.")
            return {"CANCELLED"}
        try:
            n = _apply_live_preview(context, payload)
            _LIVE["version"] = payload.get("version")
        except Exception as exc:
            self.report({"ERROR"}, "Preview import failed: %s" % exc)
            return {"CANCELLED"}
        self.report({"INFO"}, "Imported %s object(s) from Forge" % n)
        return {"FINISHED"}


class FORGE_OT_clear_preview(bpy.types.Operator):
    bl_idname = "forge.clear_preview"
    bl_label = "Clear live preview"
    bl_description = "Remove Forge live preview objects from this scene"

    def execute(self, context):
        _clear_live()
        _LIVE["version"] = -1
        return {"FINISHED"}


class FORGE_OT_confirm_selection(bpy.types.Operator):
    bl_idname = "forge.confirm_selection"
    bl_label = "Confirm selection"
    bl_description = "Send the selected Forge objects back to Forge as the objects that make up ONE unit"

    def execute(self, context):
        ids = []
        for o in context.selected_objects:
            if "forge_object_id" in o.keys():
                try:
                    ids.append(int(o["forge_object_id"]))
                except Exception:
                    pass
        # de-duplicate while preserving order
        seen = set()
        uniq = []
        for i in ids:
            if i not in seen:
                seen.add(i); uniq.append(i)
        if not uniq:
            self.report({"WARNING"}, "Select at least one Forge object in the viewport first")
            return {"CANCELLED"}
        payload = {"asset_id": _LIVE.get("asset_id"), "product_id": _LIVE.get("product_id") or context.scene.get("forge_product_id"), "object_ids": uniq}
        try:
            _forge_post_json(context, "/api/assisted/preview/confirm-selection", payload)
        except Exception as exc:
            self.report({"ERROR"}, "Could not send selection to Forge: %s" % exc)
            return {"CANCELLED"}

        # Keep only the selected unit's objects visible; hide the rest (so joints/connections can still be previewed).
        keep = set(uniq)
        kept = []
        for name in list(_LIVE.get("object_names") or []):
            o = bpy.data.objects.get(name)
            if o is None:
                continue
            oid = o.get("forge_object_id")
            if oid not in keep:
                try:
                    o.hide_set(True)
                    o.hide_viewport = True
                except Exception:
                    pass
            else:
                try:
                    o.hide_set(False)
                    o.hide_viewport = False
                    o.select_set(True)
                except Exception:
                    pass
                kept.append(name)
        # keep names list as all objects (hidden ones still exist for preview)
        # frame the remaining visible objects

        # frame the remaining objects
        try:
            for area in context.screen.areas:
                if area.type == 'VIEW_3D':
                    for region in area.regions:
                        if region.type == 'WINDOW':
                            with context.temp_override(area=area, region=region):
                                bpy.ops.view3d.view_selected(use_all_regions=False)
                            break
        except Exception:
            pass

        self.report({"INFO"}, "Sent %s object(s) to Forge (removed the rest from scene)" % len(uniq))
        return {"FINISHED"}


class FORGE_PT_panel(bpy.types.Panel):
    bl_label, bl_idname = "Forge", "FORGE_PT_panel"
    bl_space_type, bl_region_type, bl_category = "VIEW_3D", "UI", "Forge"

    def draw(self, context):
        lay, sc = self.layout, context.scene

        # Live preview works even without a Forge-built render scene.
        b = lay.box()
        b.label(text="Live preview (Assisted)")
        row = b.row(align=True)
        row.operator("forge.live_preview", text=("Stop live preview" if _LIVE.get("running") else "Start live preview"), icon=("PAUSE" if _LIVE.get("running") else "PLAY"))
        row.operator("forge.live_preview_once", text="", icon="IMPORT")
        b.operator("forge.clear_preview", icon="X")
        b.separator()
        b.label(text="Select objects for ONE unit, then:")
        b.operator("forge.confirm_selection", icon="CHECKMARK")
        b.label(text=("Connected to " + forge_url(context)), icon="LINKED")

        if sc.get("forge_product_id") is None:
            lay.separator()
            lay.label(text="No Forge render scene open", icon="INFO")
            lay.label(text="(Render-scene tools appear when you open one)")
            return
        lay.label(text="Product %s" % sc["forge_product_id"])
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
        b.operator("forge.sync", icon="EXPORT")


CLASSES = (ForgePrefs, FORGE_OT_camera, FORGE_OT_camera_from_view, FORGE_OT_lights, FORGE_OT_remove_lights,
           FORGE_OT_sync, FORGE_OT_live_preview, FORGE_OT_live_preview_once, FORGE_OT_clear_preview, FORGE_OT_confirm_selection, FORGE_PT_panel)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)


if __name__ == "__main__":
    register()
