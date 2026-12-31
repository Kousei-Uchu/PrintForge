# Using Forge: setup, the product flow and the headset

Windows is the main target. Commands are PowerShell, run from the project folder. If Windows refuses to run a script:

    powershell -ExecutionPolicy Bypass -File scripts\setup.ps1

Every script is listed in [SCRIPTS.md](SCRIPTS.md).

## One-time setup

1. Install Python 3.12 or newer and Git.
2. `scripts\setup.ps1` (installs Forge and JointLab, creates `config\config.yaml` and the database).
3. In `config\config.yaml` set `filesystem.scan_roots` to your model folders. Empty means every drive.
4. `scripts\start.ps1`. Forge opens at http://127.0.0.1:8765.
5. **Pose & render > PC screen > Install programs**: you need Blender (4.5 or newer) and OrcaSlicer or Bambu Studio. Forge also asks on its own if they are missing.
6. **Slicer setup > Find my printers and profiles**.
7. **Files > Scan for files**, then confirm which file belongs to which product in **Match files**.
8. Add your filament in **Filaments**.

For Shopify, copy `.env.example` to `.env`, fill in the shop and token (see the README), then `scripts\sync-shopify.ps1`.

To get newer versions later: close Forge and run `scripts\update.ps1`. No patch files or zips are needed.

## Slice a product

The steps along the top of **Slice a product**:

1. **Pick product.**
2. **Find file**: a suggestion, a search of your library, or **Browse this computer**.
3. **Slicer**: **Open in slicer**, leave only what makes one unit, arrange or assemble it and press Save there. Or **Use the file as it is**.
4. **Colours**: choose the filament for each colour slot.
5. **Slice**: choose printer and profiles, then **Slice**. It carries on in the background.
6. **Pose**: pose and light the model, pressing **Export scene** once for each picture you want. A product with several different prints is posed one print at a time. **Skip posing for now** parks it for later.
7. **Render**: **Preview one** first (quick, few samples), then **Render its variants**, or **Render all poses, every variant**. **Download pose file** keeps the poses.
8. **Done.**

Inside the posing view, **Preview render** draws the pose on screen without keeping it.

## Screens and headset

### PC only
Nothing extra. Pose with the mouse.

### Second screen
On **Pose & render**, press **Posing in own window** or **Preview in own window** and drag that window across.

### Quest over USB
Once only:
- Install Android Platform Tools from **Install programs**, then restart Forge.
- Turn on developer mode for the Quest.
- For live video, also install OBS (30.2 or newer) and MediaMTX there, then tick **Enable WebSocket server** in OBS under Tools > WebSocket Server Settings.

Each time:
1. Plug the Quest in, allow USB debugging in the headset, then run `scripts\quest-usb.ps1` (or press **Connect Quest over USB** on **PC screen**).
2. To watch your slicer: open the address shown in the Quest browser, then press **Start live video (OBS)**. Without OBS you still get still pictures.
3. To pose in AR: open the same address, go to **Pose & render**, press **Posing in own window**, then **Enter AR** once a model is loaded.
4. Carry on on the PC. The headset view switches to the model Forge sends.

Connect again whenever Forge restarts (JointLab gets a new port each time).

### Quest over Wi-Fi
Do the USB setup, leave the cable in, and run `scripts\quest-wifi.ps1`. It tells you when to unplug. Run it again after the headset restarts. PC and Quest must be on the same network. Anyone on that network could try to reach the headset's debugging port while it is on, so use a network you trust.

**The headset features have not been tried on a real Quest.** Try USB before Wi-Fi.
