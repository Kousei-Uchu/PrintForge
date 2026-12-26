# XR Physical Pose Prototype

This folder is an **additive prototype** for posing a Forge product model in Quest 3 AR using hand tracking, an A4 alignment sheet, and constraint-based physics posing.

No existing Forge source files were modified.

## What this is

A standalone WebXR demo that:
- loads a Forge product's saved model + scene meshes + confirmed-joint kinematics via existing APIs,
- enters Quest 3 `immersive-ar` passthrough with hand tracking,
- anchors the model to a printed A4 sheet at **1:1 real-world scale** (mm),
- lets you grab/pose parts by hand pinch while enforcing joint constraints/limits (CCD-style solver + gravity settle),
- saves the pose back through Forge's existing pose endpoints.

See `docs/xr-physical-pose-plan.md` for the full plan and integration notes.

## Files

- `index.html` — demo UI / entry point.
- `marker_sheet_a4.html` — printable A4 alignment sheet (ArUco 4x4_50 IDs 0-3, 100mm calibration bar). **Print at 100% / Actual Size.**
- `serve_demo.py` — local static server + `/api` proxy to running Forge (no Forge source changes).
- `js/xr_session.js` — WebXR session manager.
- `js/xr_input.js` — hand pinch/grab + controller fallback.
- `js/xr_markers.js` — A4 geometry + anchor math.
- `js/xr_physics.js` — local kinematics eval + constraint drag solve + gravity settle.
- `js/xr_viewer.js` — FMSH mesh loader + WebXR WebGL2 renderer (posed parts, sheet/ruler/bounds).
- `js/xr_pose_app.js` — app glue (Forge API load/save, alignment, grab-to-pose).

## Prereqs

1. Forge server running (default `http://127.0.0.1:8000`).
2. A product with: a saved model (asset/scene) and at least one **confirmed** joint (same prerequisite as the normal Movement preview).
3. Quest 3 with hand tracking enabled.
4. The printed A4 marker sheet placed flat on the desk.

## Run

Start the demo server (proxies `/api` to Forge):

```bash
python experiments/xr_pose/serve_demo.py --forge http://127.0.0.1:8000 --host 0.0.0.0 --port 8080
```

Open on desktop (to configure): `http://127.0.0.1:8080/`

Open on Quest 3 (Quest Browser):
- WebXR requires a secure context. Easiest local option: `adb reverse tcp:8080 tcp:8080` then open `http://localhost:8080/` on the Quest.
- Or serve behind HTTPS on your LAN.

## Use

1. Enter Product ID and click **Load**.
2. Click **Enter AR (Quest)**.
3. Align to the printed A4 sheet:
   - **Set origin** -> pinch the red crosshair (marker ID 0 centre).
   - **Set +X** -> pinch to the right along the sheet top edge.
   - Model appears at 1:1 real-world scale (1 mm = 1 mm).
4. Pinch near a jointed part and move your hand to pose it. Release to settle.
5. **Save pose** (stores via `PUT /api/products/{id}/poses`, same as normal flow).

## Notes / limitations

- **No source edits**; integration into the main Assisted UI is documented in `docs/xr-physical-pose-plan.md`.
- **Alignment** is manual two-point anchor (reliable baseline). Live marker CV is not used because Quest WebXR does not expose raw camera frames to web apps; WebXR image-tracking can be added as a platform enhancement.
- **Physics** is constraint-based (joint limits/CCD + gravity settle), not full rigid-body collision simulation, for stability and consistency with Forge kinematics.
- **Scale** is real-world mm. The anchor/scale data shape is intended for the follow-up "render with virtual ruler" feature.
- Meshes come from Forge's existing FMSH endpoint; very large models may be heavy on Quest.
- This is a prototype; validate on-device and harden before productizing.

## Integration (when source edits are allowed)

- Add an "Pose in XR (Quest)" button in `app/frontend/assets/js/assisted_joints.js` (movement preview / saved poses).
- Optionally add `GET /api/products/{id}/xr-pose-context` bundling model+scene+kinematics+poses.
- Store scale manifest for the virtual-ruler render feature.
- See `docs/xr-physical-pose-plan.md`.
