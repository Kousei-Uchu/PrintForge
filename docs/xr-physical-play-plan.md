# XR Physical Play / Real-Time Physics Pose (Forge)

## Goal
Use a Quest 3 to pose a 3D-printed product (e.g. Australian Shepherd) in passthrough AR on a desk, by manipulating a 1:1 virtual copy with hands as if it were the real physical object. The pose should be "physical": grab parts, lift/rotate, let gravity settle, multi-point manipulation. The long-term use includes capturing poses for the guided flow and later rendering with real-world scale (virtual ruler).

## End product (target)
- Quest 3 AR app/mode: sees desk (passthrough), shows the model at real-world 1:1 scale anchored to a printed A4 alignment sheet.
- Real-time rigid-body physics simulation: every sealed/solid part is its own simulated body.
- Natural interaction: hand tracking grab/pinch (multi-point), pick up the object, parts react with gravity and collisions like the real print.
- Ball-and-socket snap/capture joints behave by geometry (socket lip) rather than hand-authored joint definitions.
- Pose can be saved back to Forge (joint/pose values or transform snapshot) for the existing guided flow/render.
- Scale metadata preserved for future "render with virtual ruler" feature.

## Success criteria
- User can load a product (Australian Shepherd) on Quest 3 and see it at 1:1 scale on the desk.
- User can grab a part with hand tracking and move it; other connected parts respond naturally.
- Gravity + collisions make the object settle/behave like the real physical print (no parts passing through desk; captured joints stay captured).
- Multi-point manipulation works (hold body with one hand, move leg with other).
- Pose/result can be exported/saved for Forge use.
- No modification to original Forge source files; work happens in copies/additive prototype files.

## Established decisions / findings
- **Real-time interactive sim** (not offline): frame-by-frame hand input -> physics step -> render.
- **No manual joint detection desired for the main feel**: simulate every sealed mesh part as separate rigid body; let collisions/capture geometry define behavior.
- **Ball/socket snap joints** have capture lips in real prints, so collision-based capture is feasible.
- **Tolerances:** apply small shrinkage/collision margin to avoid initial interpenetration explosions.
- **Scale is real**: 1 unit = 1 mm, real gravity.
- **Collision shapes:** real-time engines need simplified collision shapes. Concave parts (sockets/holes) require convex decomposition (VHACD) into multiple convex pieces. This is preprocessing (PC-side), not per-frame.
- **Perf split:** heavy prep on PC (mesh export, convex decomposition). Simulation must run locally/on-device for low-latency hand interaction.
- **Platform options:**
  - Unity (Quest, PhysX) = best feel/end-to-end for interactive physics + hand tracking.
  - WebXR + Rapier = best Forge integration / fastest iteration; needs more work for convex decomposition + stable grabs.
  - Blender VR/rigid body = good desktop proof-of-concept, not ideal Quest hand-play UX.
- **Pragmatic path:** prove in WebXR/Rapier (integrated with Forge data) while keeping export path for Unity; use Blender/PC for prep.

## Current plan
1. [x] Build additive WebXR prototype scaffold (no Forge source edits).
   - Files: `experiments/xr_pose/` (index.html, serve_demo.py, js modules, marker sheet, README).
   - Reuses existing Forge APIs (product/model/scene/meshes/kinematics/poses).
2. [x] Make it runnable on Quest + Australian Shepherd (product 60).
   - Demo server with `/api` proxy, LAN/adb-reverse instructions.
   - Prebaked cache for asset 4110 (scene + meshes) to avoid slow Forge scene/mesh generation.
3. [x] Debug runtime on Quest (WebXR prototype).
   - Fixed: model response shape (`model.model.asset.asset_id`).
   - Fixed: XRInputSourceArray `.find()` compatibility.
   - Fixed: double mm->m scaling (model/sheet were 1000x too small).
   - Fixed: unlit model shader fallback.
   - Added: remote client log endpoint (`/__log`) and on-device debug markers.
   - Result: model renders at 1:1; grabs detected and pose API updates sent. WebXR kept as reference; main path switched to Unity.
4. [x] (Started) **Unity physics-first prototype (no joint detection).**
   - Created additive Unity project: `experiments/xr_pose_unity/` (Unity 6000.6.9f1, Android/OpenXR manifest, Meta XR scoped registry).
   - Exported per-part assembled meshes from Forge cache: `tools/export_fmsh_to_objs.py` -> `Assets/StreamingAssets/physics_export/` (27 parts, manifest.json).
   - Runtime scripts: `PhysicsPoseLoader.cs` (OBJ load -> Rigidbody + convex MeshCollider, mm->m, 1:1), `SimplePinchGrabber.cs` (XR Hands pinch grab + editor mouse fallback), `PhysicsPlayBootstrap.cs` (desk floor).
   - Sideload path documented (SideQuest adb found at `C:\Users\amacc\AppData\Local\Programs\SideQuest\resources\platform-tools\adb.exe`).
5. [ ] **Next: make it runnable on Quest 3 (Unity).**
   - Open project in Unity 6000.6.9f1, resolve packages (Meta XR SDK / OpenXR / XR Hands).
   - Create scene: XR Origin (Quest/OpenXR) + PhysicsRoot (loader/bootstrap) + left/right pinch grabbers + desk plane.
   - Build Android APK and sideload via SideQuest/adb.
   - Validate real-time grab + gravity + collisions on-device.
6. [ ] Convex decomposition / capture validation.
   - Generate convex hull sets for socket/hinge parts (VHACD or Blender prep script).
   - Replace single convex collider with compound colliders per part.
   - Validate ball-socket capture and hinge pin behavior with small collision margin.
7. [ ] Save pose back to Forge.
   - Map simulated transforms to Forge joint values or store transform snapshot.
8. [ ] Evaluate feel/perf on Quest; iterate.

## Current point of progress (2026-12-25)
- Plan/docs created (`docs/xr-physical-play-plan.md`, hard-linked to `Downloads\xr-physical-play-plan.md`).
- WebXR prototype (reference): renders 1:1, grab detected, pose API updates sent. Kept in `experiments/xr_pose/`.
- Unity prototype started (main path): `experiments/xr_pose_unity/`.
  - Per-part OBJ export done for Australian Shepherd (asset 4110, objects 6+22) -> 27 parts in `Assets/StreamingAssets/physics_export/`.
  - Loader/grab/bootstrap scripts created.
  - Unity 6000.6.9f1 confirmed installed; Android build support present; SideQuest adb found at `C:\Users\amacc\AppData\Local\Programs\SideQuest\resources\platform-tools\adb.exe`.
  - ADB shows no connected Quest device right now.
- No Forge source files modified. All work is in `docs/`, `experiments/xr_pose/`, `experiments/xr_pose_unity/`.

## Notes / ideas
- The user explicitly wants "play with it like the real thing" (real-time, gravity, collisions, multi-point hands), not slider posing.
- "No detection" means geometry-driven joints (collision/capture), not authored kinematic joints.
- Need to confirm part meshes are sealed and in assembled pose for collision sim.
- Convex decomposition can be precomputed on PC and shipped as sidecar files.
- Possible debug mode: show collision hull wireframes.
- Possible fallback: if capture geometry is too fiddly, auto-snap ball-socket centers as a soft constraint but keep collision bodies.
- WebXR limitation: no raw camera frames on Quest; marker CV stays optional, manual A4 anchor is baseline.
- Consider exporting a Unity-ready manifest (glTF parts + transforms + scale + optional hulls) from Forge data.

## Questions / open
- Target runtime for v1: WebXR-only (inside Forge) or Quest-native Unity app?
- Do we have (or can we export) per-part meshes in assembled positions for the Australian Shepherd?
- Acceptable to start with convex-hull-per-part approximation (may lose socket capture) before full decomposition?
