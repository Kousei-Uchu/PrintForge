# XR Physical Pose (Quest 3) - Plan / Prototype

Status: prototype built as additive files only (no existing source modified).  
Target device: Meta Quest 3 (Quest Browser, WebXR).  
Date: 2026-12-22.

## Goal

Add a way to do the "pose" step of the Assisted guided flow against a **physical copy of the model on a desk**, using:

- Meta Quest 3 passthrough AR (`immersive-ar`)
- Hand tracking (pinch/grab to pose parts)
- A printed **A4 alignment sheet** with fiducial codes placed on the desk
- Real-world scale calibration (mm-true), so the virtual model matches the physical print
- A lightweight physics/constraint simulation so posing feels physical (joint limits, gravity settle, floor/desk collision)

The scale/alignment output is also the foundation for a later feature: rendering the product with scale included as a virtual ruler.

## Non-goals (this slice)

- No changes to existing source files (other agents are editing). This is delivered as new files + an integration guide.
- No server-side pose solver changes required; the prototype reuses existing kinematics/pose APIs.
- No reliable Quest camera-frame computer vision (Quest WebXR does not expose raw camera frames to web apps). Marker detection is implemented as a pluggable module with a manual anchor fallback that is guaranteed to work.
- No full rigid-body collision between model parts (expensive / unstable). We use joint-constraint posing + gravity settle + desk-plane collision.
- No saving of XR anchor state to DB yet (pose values are saved through the existing pose API).

## What exists today (reused)

- Assisted guided flow: `app/frontend/assets/js/assisted*.js` (pose step is the movement preview inside joints/poses UI).
- Kinematics model: `app/services/assisted/kinematics.py`.
  - joints: revolute (1 dof, axis+centre), spherical (3 dof, xyz), contact (rigid).
  - `POST /api/products/{id}/kinematics/pose` computes per-part 4x4 matrices from values, clamped to limits.
  - `GET/PUT /api/products/{id}/poses` saves named poses.
- Viewer pose application: `viewer_gl.js` / `SoftViewer._partMatrix` applies per-part matrices.
- Scene/mesh data: `GET /api/assisted/assets/{id}/scene`, `GET /api/assisted/assets/{id}/meshes?ids=...` (binary FMSH format).
- Product model: `GET /api/products/{id}/model`.

All of these are read/used as-is by the prototype.

## User flow (desk / Quest 3)

1. On desktop, open the XR Pose prototype page (`experiments/xr_pose/index.html`) served locally and point it at the running Forge server.
2. Pick a product that already has a saved model + confirmed joints (same prerequisite as the movement preview).
3. Print the A4 marker sheet (`experiments/xr_pose/marker_sheet_a4.html`) at **100% scale**. Place it flat on the desk next to the physical print.
4. Put on Quest 3, open the page in Quest Browser, click **Enter AR**.
5. **Align**: place the virtual origin on the sheet's corner/crosshair.
   - Primary (guaranteed): hand pinch on the sheet origin, then pinch on the X direction mark - sets position + rotation + scale from known A4 size.
   - Optional: image-tracking / marker-detection module when platform support is available (pluggable).
6. **Calibrate scale**: the sheet is A4 (210 x 297 mm). The app sets world units to millimetres; a "match physical size" slider shows real size (1:1) and allows explicit scale confirmation. The model's bounding box dimensions are displayed in mm.
7. **Pose**: virtual model appears at real size on the sheet. Pinch a part to grab it; move/rotate your hand to articulate it. Joint constraints/limits are enforced (same rules as kinematics). Physics settle keeps it resting on the desk plane.
8. **Save**: press "Save pose" to POST the joint values back to Forge (`/api/products/{id}/poses` or the existing pose flow). The pose is then available to the normal guided flow / render scene.
9. **Scale/ruler output (foundation for later)**: the session exports a scale manifest (`mm_per_unit`, anchor points, model bounds, A4 reference) so a later render pass can draw a virtual ruler/scale bar in the image.

## Alignment & scale design

### A4 sheet

- Physical size: 210 mm (width) x 297 mm (height), portrait.
- Coordinate system: origin at top-left marker centre; +X to the right (210mm), +Y down the sheet (297mm), +Z up from desk.
- Four ArUco 4x4_50 markers (IDs 0,1,2,3) at corners, each 40mm, with known centre positions:
  - ID 0 (TL, origin): (20, 20) mm
  - ID 1 (TR): (190, 20) mm
  - ID 2 (BR): (190, 277) mm
  - ID 3 (BL): (20, 277) mm
- A 10mm grid/ruler border and a 100mm calibration bar for visual verification.
- Printed at 100% scale; "do not scale to fit" note.

### Why this works

- Known marker spacing gives a metric reference independent of camera intrinsics drift.
- Even with manual placement (no camera CV), the user can align to the printed crosshair and the app knows A4 is 210x297mm => exact scale.
- The same sheet becomes the "virtual ruler" reference for later rendering.

### Scale

- Internal scene unit = 1 mm (matches Forge model units and Blender export convention).
- `worldScale = userScale * anchorScale` where anchorScale is derived from the A4 reference.
- UI shows: model size (mm), scale %, "1:1 real size" lock.

## Physics / posing model

The prototype uses a **constraint-based physics pose solver** (stable, matches kinematics):

- Each part is a rigid body with pose matrix.
- Joints from kinematics tree become constraints:
  - revolute: 1 angular dof about measured axis through centre, clamped to [limit_min, limit_max].
  - spherical: 3 angular dof, clamped per-axis to limits.
  - contact: fixed.
- Hand grab (pinch): selects nearest part; computes desired delta from hand motion; solves joint angles along the kinematic chain (CCD-style single-chain solve) so the grabbed part follows the hand while respecting limits.
- Gravity settle (optional toggle): when not grabbed, unapplied joints relax toward rest within a small gravity bias; desk plane (z=0) prevents penetration.
- Floor/desk collision: model bounding points clamped above z=0 plane.
- On release, joint values are read back and sent to the existing pose endpoint for an authoritative kinematics pose (source of truth remains kinematics.py).

This keeps behaviour consistent with the existing movement preview and render scene.

## New files (this prototype)

```
docs/xr-physical-pose-plan.md                  (this document)
experiments/xr_pose/index.html                 standalone demo UI
experiments/xr_pose/marker_sheet_a4.html       printable A4 alignment sheet
experiments/xr_pose/serve_demo.py             local static server + /api proxy to Forge
experiments/xr_pose/README.md                  run/test instructions
experiments/xr_pose/js/xr_session.js           WebXR session + ref spaces
experiments/xr_pose/js/xr_input.js             hand tracking / pinch / grab
experiments/xr_pose/js/xr_markers.js           A4 sheet geometry, ArUco defs, anchor math
experiments/xr_pose/js/xr_physics.js           constraint solver + gravity settle
experiments/xr_pose/js/xr_viewer.js            WebXR WebGL2 renderer for meshes
experiments/xr_pose/js/xr_pose_app.js          app glue, Forge API, UI, save
```

No existing files modified.

## Integration plan (later, when source edits are allowed)

1. **Frontend route/button**: add "Pose in XR (Quest)" button in `assisted_joints.js` near the Movement preview / Saved poses area; opens `/xr-pose?product=<id>` or a modal.
2. **Serve module**: move `experiments/xr_pose/` to `app/frontend/assets/xr/` or add a Flask route to serve it; or bundle into the existing frontend build.
3. **API (optional, additive)**: 
   - `GET /api/products/{id}/xr-pose-context` -> bundles model, scene, mesh ids, kinematics, poses in one call (reduces round trips on headset).
   - `POST /api/products/{id}/xr-scale` -> stores scale manifest for the render-ruler feature.
4. **Render ruler feature (the stated follow-up)**: read stored scale manifest; in `render_scene.py`/compositor overlay a metric ruler/scale bar using the known mm_per_unit and model bounds.
5. **Deeper integration**: reuse `GLViewer` mesh loader (`FMSH` parser) directly; share kinematics math.
6. **Image tracking**: when Quest browser supports WebXR image-tracking reliably, register the A4 marker images as tracked images in `xr_session.js` (hook already present).

## Risks / notes

- Quest Browser WebXR hand tracking is supported, but behavior varies by OS version; the demo includes controller-ray fallback.
- Raw camera frames are not available to WebXR web apps on Quest; true live marker CV would need a native app or a WebRTC camera workaround. Manual anchor is the reliable baseline.
- Physics is constraint-based (not a full physics engine) by design for stability and consistency with Forge kinematics.
- The demo loads meshes from the Forge API; it must be served over HTTPS or localhost for WebXR (Quest requires secure context; localhost via adb reverse or LAN HTTPS).
- Large meshes may be heavy on Quest; the demo uses the same decimated/parted mesh data and caps draw calls.

## Acceptance criteria for prototype

- New files only; no existing source edits.
- Printable A4 marker sheet with correct dimensions and marker IDs/positions.
- Demo page can: load a product model from Forge, enter immersive-ar, show hand pinch status, place/scale model on A4 anchor, pose joints by grabbing parts, apply joint limits, save pose back via existing API.
- Clear run instructions.
