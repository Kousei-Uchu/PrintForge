# Forge XR Physical Pose (Unity / Quest 3)

Additive Unity prototype for the "pose like the real object" goal. **No Forge source files modified.**

## What this is
- Loads Australian Shepherd (product 60 / asset 4110) per-part meshes exported from Forge cache.
- Spawns each part as a rigid body with gravity + collisions so you can grab and play with it in real time.
- Target: Quest 3 passthrough AR, hand tracking / controllers, 1:1 real-world scale.

## What's here
- `tools/export_fmsh_to_objs.py` - exports per-part OBJs + manifest from `experiments/xr_pose/cache/`.
- `Assets/StreamingAssets/physics_export/` - exported part OBJs + `manifest.json` (assembled pose, mm).
- `Assets/Scripts/PhysicsPoseLoader.cs` - runtime loader: OBJ -> mesh -> Rigidbody + convex MeshCollider.
- `Assets/Scripts/SimplePinchGrabber.cs` - pinch grab (XR Hands subsystem) + mouse fallback for editor.
- `Assets/Scripts/PhysicsPlayBootstrap.cs` - creates desk/floor.
- `Packages/manifest.json` - Unity packages (XR/OpenXR/XR Hands/XRI). Meta XR scoped registry included.

## Open in Unity
1. Unity Hub > Add > select `experiments/xr_pose_unity` (Unity 6000.6.9f1 installed).
2. Let Unity import. If packages resolve, you're set.
3. Install Meta XR SDK (recommended for Quest hand tracking + passthrough):
   - Window > Package Manager > My Registries / Add by name `com.meta.xr.sdk.core` (Meta XR registry is already in manifest), or use Meta XR Project Setup Tool.
   - Enable OpenXR + Meta XR feature group for Android.
4. Create a scene:
   - Add an XR Origin (XR Rig) configured for Quest (OpenXR).
   - Create empty `PhysicsRoot` with `PhysicsPoseLoader` + `PhysicsPlayBootstrap`.
   - Set `PhysicsPoseLoader.anchor` to a transform placed where the A4 sheet sits (or leave null to spawn at origin).
   - Add `SimplePinchGrabber` objects for left/right hands (or use Meta Interaction SDK grab interactors).
   - Add a floor/desk plane at y=0.
5. Project Settings:
   - Platform: Android. Texture compression ASTC. Min SDK 29+.
   - XR Plug-in Management: OpenXR + Meta Quest feature group.
   - Hand tracking enabled.

## Build & sideload (Quest 3)
Connect Quest 3 via USB (developer mode). Then:

```powershell
$adb = "C:\Users\amacc\AppData\Local\Programs\SideQuest\resources\platform-tools\adb.exe"
& $adb devices
# Build APK from Unity (File > Build Settings > Android > Build) to build/ForgeXRPhysicalPose.apk
& $adb install -r .\build\ForgeXRPhysicalPose.apk
```

Or use SideQuest UI to install the APK.

## Notes / limitations (important)
- **Collision shapes are convex-hull approximations right now.** This means socket cavities are "filled in" for collision, so ball-in-socket capture will NOT behave like the real print yet. The real fix is convex decomposition (VHACD) per part (PC prep) so sockets keep their cavity/lip.
- Each part is a separate rigidbody. Gravity + collisions + hand grab works, but joint capture fidelity depends on collision shapes.
- Meshes are in assembled pose (mm, scaled to meters). Anchor placement should map to the printed A4 sheet (1:1).
- No Forge source files were modified. Data comes from prebaked cache / Forge API exports.

## Next steps
- Generate VHACD convex decomposition per part (Blender/Python) and load as compound colliders.
- Add two-hand grab / multi-point manipulation.
- Add A4 marker/anchor alignment (or image tracking) for desk placement.
- Map physics pose back to Forge kinematics pose / save via API.
- Tune mass, friction, solver iterations, collision margins for print-clearance feel.
