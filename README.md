# Forge

Local, AI-assisted 3D printing asset management and production intelligence. See the specification for the full
design; `IMPLEMENTATION_STATUS.md` says what exists today and `DECISIONS.md` records deviations.

**Current state: Phases 0-5.** A searchable SQLite catalogue of local 3D/print files (including inside archives)
plus a read-only local copy of your Shopify catalogue. Products are matched to files with a reviewable, explainable score. Models can be sliced with your installed slicer. Slice results become estimated production costs. The AI agent is not built yet.

## Windows quick start
1. Install Python 3.12+.
2. `scripts\setup.bat` (venv, dependencies, `config\config.yaml`, database).
3. Edit `config\config.yaml`: set `filesystem.scan_roots` (e.g. `["D:/", "E:/3D Models"]`); leave empty to scan all drives.
4. `scripts\start.bat` opens http://127.0.0.1:8765. Use **Assets > Scan**.

Other scripts: `backup.bat` (consistent DB backup to `data\exports`), `reindex.bat [full]` (scan via the running app).

## macOS quick start (Apple Silicon / Intel)
1. Install Python 3.12+ (Homebrew: `brew install python`).
2. `bash scripts/setup.sh` (venv, dependencies, `config/config.yaml`, database).
3. Edit `config/config.yaml`: set `filesystem.scan_roots` (e.g. `["/Users/you/3D Models", "/Volumes/Drive"]`); leave empty to scan `/Volumes`.
4. `bash scripts/start.sh` opens http://127.0.0.1:8765. Use **Assets > Scan**.

Other scripts: `scripts/backup.sh` (consistent DB backup to `data/exports`), `scripts/reindex.sh [full]` (scan via the running app), `scripts/dev.sh` (auto-reload).
Optional: `scripts/install_startup.sh` starts Forge at login via a LaunchAgent (`scripts/uninstall_startup.sh` removes it).

## Shopify (read-only by default)
1. In Shopify admin create a custom app and give its Admin API access `read_products` (add `write_products` only if you will use write-back below).
2. Copy `.env.example` to `.env` and set `SHOPIFY_SHOP=your-store` and `SHOPIFY_ACCESS_TOKEN=shpat_...`.
3. In Forge open **Products > Test connection**, then **Sync products**. Later syncs are incremental; tick
   *Full sync* occasionally to detect products deleted in Shopify (they are kept, marked as no longer present).
The token never reaches the browser, the logs or the AI model. Forge does not write to Shopify unless you turn write-back on.

### Optional: write production data back to Shopify
Off by default. To use it: give the token `write_products`, set `shopify.write_back_enabled: true` in `config.yaml`, restart, then on
**Products > Shopify write-back** type the confirmation phrase. Forge can then write only the `forge.*` product metafields
(print time, filament usage, filament cost, production cost, printer profile, last calculated, production status), as typed values,
for products with a recommended configuration. You *Preview plan*, review every value, and approve that plan; nothing else is sent.
Values someone edited in Shopify are never overwritten (reported as conflicts), unknown values are skipped, and slicer numbers stay
blocked until `production.slicer_mapping_confirmed` is true. Try one product first; this has not been run against a real store.

## Matching products to files
1. Scan your files (Assets) and sync Shopify (Products).
2. **Matching > Find matches.** Each suggestion shows a 0-100 score and a **Why?** breakdown. Tiers: high >= 90,
   review >= 70, low >= 40. Scores are rule-based weights, not probabilities.
3. **Confirm** or **Reject**, choose a relationship type (primary model, extra component, shared model...), or link
   a file by hand from the product's detail panel. You can also mark a product *No local model*, *Made externally*
   or *Excluded*. Confirmed links are permanent; rejected ones are never suggested again.
Nothing is confirmed automatically unless you turn on `matching.auto_confirm_enabled` (and even then only for an SKU
or Shopify-id hit with a clear lead). Tune weights and thresholds under `matching:` in `config.yaml`.

### Optional: match by picture and weight
Files with completely different names can still be found by what they look like. Turn on **Matching > Visual matching**, pick a local
Ollama vision model (for example a 7-12B vision model that fits your GPU), and run it. Forge renders a thumbnail of each model, has the
model describe each model and each Shopify product photo once, compares the descriptions, and asks the model "same object?" for a short
list per product. Shopify variant weight is compared with slice filament grams or model volume as a corroborating hint. All of this only
adds to the score; you still confirm every link. Weights are editable on that panel. Off by default.

## Plates: what is on the build plate
Open a completed slice job (Slicing > Jobs) and press **Analyse what is on this plate**. Forge reads the project 3MF, groups identical
objects, matches the groups to the products whose files you have **confirmed**, and shows complete sets per product, spare or missing
parts, and each product's share of the plate when several products are printed together. Set how many copies of a component make one set
with the component quantity (`PUT /api/plates/links/{id}/quantity`). Review, fix any group, and **Confirm**; **Calculate costs** then
writes one cost record per product. Nothing is guessed: unreadable or ambiguous plates are flagged for review.

## Slicing
1. Set `slicers.orcaslicer.executable` (or `bambu_studio`) in `config.yaml` if it isn't found automatically.
2. **Slicing > Check installed version** runs the slicer's `--help` and shows which needed options it supports.
3. Export *full* machine / process / filament settings JSON from the slicer and **Register** them (Forge keeps the path and
   a hash; the files are never changed). Then pick a model, tick profiles and **Slice**.
Forge slices a copy, reads print time and filament use from the slicer's output, and shows the exact command used. A project
3MF carries its own settings; an STL without a machine+process profile uses the slicer's defaults and is flagged.

## Filaments
**Filaments** is your library: manufacturer, material, colour name and hex, URL, spool count, density, transmission distance,
reflectivity, roughness, finish, spool price and weight, and the slicer's own preset per printer. As you type, the editor shows a demo
of the material Forge generates; **Save** stores the material with the filament. The material is an approximation: every property
records where it came from (maker's claim, measured, eyeballed), and the editor explains how to measure each one. A *placeholder*
filament holds the default values used when a product's colour slot is unfilled.

## Parts
**Parts** holds things you buy elsewhere (switches, magnets, screws). Give each part its purchase options (a pack of N for a total price),
tick the options to cost from, and enter how many you have; the history of stock changes is kept. Then open a product (**Products**) and add
a part slot such as "Keyswitch" (quantity per product), and the parts that may fill it. The slot is costed at the **dearest** part, and the
total appears as "Additional parts" in the cost record (per product, times units). A part with no usable cost makes the cost unknown and the
record partial, never zero. Automatic stock use when you mark a product assembled is planned (DECISIONS D35) and not built.

## Assisted mode
**Assisted** (first slice) walks one product at a time: pick the product, pick its model file (the top 10 matches from **Matching**, or search your
library for a 3MF, STL or OBJ), then click the objects in the 3D viewer that together make **one** product (set a quantity if a product uses
several copies). **Save product model**, then add **colour slots** (body, eyes...) with the objects printed in each colour and an optional
placeholder filament, and choose a filament per slot for each variant. Variants that are the same model in a different colour only differ in
this table; "copy from" starts one from another. The viewer is a simple picture (thinned meshes, a grid fitted to the plate), not a slicer
preview. Joints are in the next paragraphs (ROADMAP, DECISIONS D36).

**Plate, slice and cost** (step 6 of the Assisted page, 0.14.0): choose the slicer, printer, machine and process profile, and which variant's
filaments to slice with, then **Check the plan**. Forge shows the single plate it will build (the product's objects x quantities, in your file's
orientation), which colour slot is which extruder, the filament and slicer preset behind each slot, and a double-check of the slicer settings
against your printer and filaments (nozzle, bed, layer height, infill, prime tower, filament density and material...). Edits are saved as a
**copy** of the profile; your original files are never changed. **Slice** runs your installed slicer on the generated copy, then **Cost every
variant from this slice** prices each variant from the one slice: its own filament per colour slot (grams rescaled by density when the
material differs), unfilled slots and out-of-date slices flagged. Everything in the product is printed for now (assembly comes with joint
detection), only one plate is built, and the generated file's colour-slot tags have not been checked against a real Orca Slicer or Bambu Studio
yet (DECISIONS D37).

**Joints** (panel 3b, 0.15.0): once a model is saved, **Find joints** looks for hinges, pins, axles and ball joints between the parts *inside one
object* (a slicer project keeps an articulated model as one object made of parts in their assembled positions). Each candidate shows which two
parts, the kind it guessed (you can re-type it), a rough score and the pin/bore sizes, and is marked in the viewer. **Confirm** or **Reject** each; searching
again never undoes your decisions. The score is a rank, not a probability, and the detector has only been tuned on one real model, so treat it as a
helper. Nothing uses the confirmed joints yet (no movement preview, and the plate still prints every part). Parts that are negative parts or
modifiers are skipped, and a model with painted colours has its paint carried into the generated plate (0.17.0, DECISIONS D43; unverified in a real slicer), so the file's own filaments become extruders 1..N in the plan, unless an object is mirrored, which drops its paint with a warning (D38, D39).

**Movement preview** (0.16.0): under the joint list, once at least one joint is *confirmed*, sliders turn hinges (one angle) and ball joints (three angles) and the viewer moves the parts. You can choose which part stays fixed. It is a picture of how the parts could turn: no collision checks and not physics. Each driven joint has a **Range you allow** (min and max degrees, 0 = the file's own position; "no limit" clears it): the sliders follow it and a pose is held inside it, and the page says when a value was moved. **Saved poses** (0.19.0): name the pose you have set and keep it per object; Apply puts it back, Delete removes it, and a pose whose joints are no longer confirmed shows as old.

**Blender** (0.15.0): the header shows whether Blender was found (`blender.executable` in `config/config.yaml`, otherwise PATH and the usual Windows/macOS
locations); `POST /api/blender/probe` reads its version. Nothing else uses Blender yet (render scenes are milestone 4).

## A product split over several files
In **Assisted**, on the file step, add each 3MF under **Product split over several files?** and press **Combine and open**. Forge makes one
project (the file with the most plates, then objects, leads; the others' plates and filaments are added after its own) and opens it in your
slicer. Arrange it there and press **Save**. Forge waits for the file to finish writing, adds it to the library and carries on. Printer and
process settings come from the leading file. The page lists anything that could not be carried over. The files you chose are not changed.
Projects go to `data/projects` unless `slicing.project_folder` says otherwise. Checked with OrcaSlicer's command line, not yet in a slicer
window or with Bambu Studio.

## Finding your Orca filament preset (for the later open-in-slicer feature)

Not used yet; Forge only needs the file path once milestone 4 lands. From Orca's usual layout (from knowledge, not checked on your machine): user presets are JSON files under the OrcaSlicer user folder.
- Windows: `%APPDATA%\OrcaSlicer\user\default\filament\` (paste into the Explorer address bar)
- macOS: `~/Library/Application Support/OrcaSlicer/user/default/filament/`

Each saved filament preset is a `<name>.json` there, next to a `<name>.info`. Pick the file for your Orca Master Filament Preset and keep its path.

## Scanning a spool photo

On the Filaments page press **Scan a spool photo** and take or choose 1 to 3 photos of the printed side of a spool. Forge shrinks them in the browser,
a vision model reads the label (brand, product line, material, colour name, diameter, weight, temperatures), and, if web search is on, Forge looks the
product up and reads a few pages. You get a **draft** in the filament form: nothing is saved until you press Save. Every value says where it came from
(the photo, a web page with the quote it came from, or the typical value for the material). A web value is only kept if the model's quote really is on the
page and contains the number. You need a vision-capable Ollama model: set `spool_scan.vision_model` or `matching.vision.model` in `config.yaml`
(qwen3-coder cannot read images). Web search is `spool_scan.web_search`; DuckDuckGo needs no key, or point it at your own SearXNG. Forge only searches
and fetches while you scan a spool, and refuses private network addresses. Not yet tried against a real model or the real web: check the draft against the spool.

## Open in your slicer, slice queue

On the Assisted page, step 6: **Open in slicer** builds the product's plate, has the slicer's command line write it as a project with your chosen printer,
process and filament presets loaded (Orca uses your Orca Master Filament Preset for every colour slot; press "Find my Orca preset" once and confirm it),
and opens the slicer's own window on it. Each variant row also has an **Open in slicer** button. Slice there as usual, then File > Export > Export plate
sliced file, paste that file's path under "I sliced it in the slicer myself" and press Import: the slicer's own time and filament numbers become a result
(and costs) for the product. If the slicer's command line cannot embed the presets, the plain plate opens and you pick the presets yourself.
**Add to slice queue** queues the product with the same settings; the queue panel shows position and status and can cancel what is waiting. Slices run
`jobs.max_concurrent_slices` at a time (default 1). The slicer is preselected from the file: a 3MF saved by Orca Slicer defaults to Orca, one saved by
Bambu Studio to Bambu Studio. Not yet tried against a real slicer.

## Cleaning up a big library

On the Assets page the **Library** panel shows how many files are print files and how many were weeded out. **Analyse library** (it runs in the background and
moves nothing) does three things: it tells print files from other files by name AND contents (G-code is an internal snippet if it is a short macro, full of
{placeholders} or has almost no extrusion; slicer presets, 3MF files with no geometry and images are set aside), it reads each 3MF's saving application and
version and its filament count, and it groups files, folders and zips that are the same project (`Dragon`, `Dragon v2 (1)`, `Dragon.zip` and an unzipped
copy are one project) and marks the most recently modified copy of each file as the main one, with older versions and identical copies noted. The default
view shows only the main copy of each print file; **Weeded out** shows the rest, and nothing is ever deleted. **Projects** lists the groups to review:
Confirm, Ignore, Make main for a different copy, or Remove from project. A confirmed group takes in new copies by itself. Press **Re-group projects** after a
scan. Everything is a guess from names and contents and is shown with its reason, so check it.

## Speed, layout and keyboard (0.30.0)

The sidebar groups the pages (Overview, Library, Make, System). Press Ctrl+K to type a page name, or press `g` and then the letter shown beside a page in the sidebar. `/` jumps to the search box, `j` and `k` move through rows, Enter opens one, Esc closes a pop-up or the side panel, and `?` lists them all.

How many files Forge reads or hashes at once is chosen from your CPU cores and free memory; the header shows it and hovering gives the numbers. To change it, set `performance.max_workers`, `library.analyse_workers` or `filesystem.hash_workers` in `config.yaml`. On a spinning hard disk set `filesystem.hash_workers: 1`. Pictures of models are drawn the first time a page asks for them and kept in the data folder.

To compare timings on a made-up 8,000-asset library: `python scripts/bench_scale.py`. For hashing: `python scripts/bench_scan.py`.

## Render scene (0.31.0)

In Assisted mode, step 7 builds a Blender scene for the product: every part as its own mesh, a pivot at each joint you confirmed (hinges turn only about their axis and stop at the range you set), and a material per colour slot made from the filament's saved properties. Choose which variant's filaments colour it, or use the placeholders, and press Build. The scene is saved in `data/render/product_<id>/scene.blend`; "Open in Blender" opens it on this PC so you can pose it and set the camera. Building again replaces the scene only if you tick the box, and the old file is kept as `scene.previous.blend`. Forge needs to know where Blender is: click the blender chip in the header if it has not found it. Saved poses, camera and the renders come in the next version.

To run the Blender test: `FORGE_TEST_BLENDER="C:\path\to\blender.exe" python -m pytest tests/integration/test_render_scene.py`.

## Painted colours in renders (0.34.0)

If the model file paints triangles with the project's filaments (a Bambu Studio or Orca project), the scene shows that paint. Each filament the file paints with takes the colour from the variant's paint-colour mapping (step 5); a filament with no mapping shows the colour the file itself gives it. Build the scene again once in step 7 to get this.

## Cameras, poses and renders (0.32.0)

Step 8 in Assisted mode. In Blender (Open in Blender, step 7) add a camera and place it, turn the joints to a pose if you want one, and save the file. Back in Forge press "Read cameras and pose from Blender" (type a pose name first if you want the joints saved as a pose). Then choose the variants, camera, pose, picture size and samples and press Render: one image per variant, in Blender Cycles with the denoiser, on a plain studio set-up with a white or transparent background. With no camera chosen Forge frames a three-quarter view of the model. Images are kept in `data/render/product_<id>/renders/` and are not uploaded anywhere.

Tick "Printed look" to add layer lines to the images. It uses the layer heights saved by the product's latest slice (slice it once in step 6 first) and the way up each part is printed, so lines run the right way on loose parts printed on their side. Scenes built before 0.33.0 need building again once. It is a shading effect: the outline stays smooth.

Cycles on a CPU is slow at the default size (1600 by 1600, 128 samples). Try 400 by 400 at 16 samples first. The defaults, the denoiser, GPU use and the time limit are in the `render` section of `config.yaml`; `use_gpu: true` tries Blender's GPU rendering and falls back to the CPU.

## Scripts (Python)

The **Scripts** page is an in-app Python editor for bulk jobs. It colours the code, underlines mistakes with a suggestion (`a.filamnets` gives "did you mean
filaments"), and completes names as you type (Ctrl+Space too) by following what each variable holds: after `for a in assets.sources():` it knows `a` is a file.
Scripts start with `assets`, `projects`, `products`, `filaments`, `printers`, `queue`, `files`, `sql`, `log` and `table` already available:

    for a in assets.where(ext="3mf", origin_app="orcaslicer"):
        a.set_slicer("orcaslicer")
    many = assets.sources().where(lambda a: (a.filaments or 0) >= 3)
    table(many, "filename", "filaments", "folder")

Filters take `field=value` and `field__gte`, `__contains`, `__startswith`, `__regex`, `__isnull` and more, or a lambda. Reading is always real; every action (set a
slicer, hide, change a file's role, link to a product, queue a slice, confirm or merge projects, move or quarantine a file) is only CHECKED in a **Dry run** and
shown in "What it does"; **Apply** (enabled only after a dry run of that exact script) carries them out. A script runs in its own Python process with a time
limit, without Forge's secrets in its environment, and can be stopped. File moves only go inside `filesystem.allowed_write_roots`, never overwrite, are journalled
and can be undone (the Undo button, or `files.undo(batch)`); "removing" a file moves it to a quarantine folder; Forge never deletes a file. Plain Python inside a
script (open, os, shutil) is NOT covered by the dry run, so read a script before pressing Apply. Fields include what the clean-up stored (role, project, newest
copy, saving app and version, filament count), `never_opened`, and on Windows `downloaded_from` (the website, from the file's Mark of the Web; for a file in a zip,
the zip's). Ten example scripts are built in.

## Production costs
1. **Production > Add printer.** Average power, purchase price, lifetime hours and a maintenance allowance per hour. Filaments are on the
   **Filaments** page; enter the **net** spool weight (the filament, not the spool) and what you paid.
2. **Settings > Electricity** holds the printer power table (average and maximum per printer) and the slider for how conservative to be.
   Built-in starting values (editable): electricity 0.035/kWh, consumables 0.15/h, energy and filament margins 25% added to cost,
   fallback spool 30 per 1000 g. A cost record lists every default that stood in for a missing value. Labour, packaging and machine
   cost stay out until configured, and are listed as not configured.
3. Slice with a printer and filaments chosen, then open the result on Production and **Calculate cost**. Totals marked
   PARTIAL are missing a core input. Every calculation is kept, so later price changes never rewrite history.
4. **Export CSV/JSON** from the Production page. Forge never changes Shopify prices.
All times and costs are estimates; check one against the slicer and your own arithmetic before relying on them.

## Assistant and jobs
Open **Agent**, pick an installed Ollama model and click *Check tool calling* before first use. The assistant answers from your
database through tools; it cannot delete or edit originals or start prints, and can change Shopify only by asking you to approve a write-back plan. Risky actions (organising files,
large bulk slices) wait on an **Approve / Decline** card, also listed on the **Jobs** page. *Emergency stop* cancels everything
and blocks new work until you press *Resume agent*. Tune `agent:` and `jobs:` in `config.yaml`.

## History, reports and startup
**History** lists sync and scan runs (with failure reasons) and the audit trail; it also links the printable production report.
`scripts\install_startup.bat` starts Forge at Windows logon (`uninstall_startup.bat` removes it; both untested on Windows). On macOS use `scripts/install_startup.sh` / `scripts/uninstall_startup.sh` (LaunchAgent).
`python scripts/package_release.py <version>` builds a release zip without your config, database or logs.

## Configuration
`config/config.yaml` (copy of `config.example.yaml`). Any value can be overridden with env vars:
`FORGE__AI__BASE_URL=http://192.168.1.154:11434`. Secrets go in environment variables, never in YAML.

## Behaviour worth knowing
- Originals are never modified or deleted. Archives are read as streams, never extracted to disk.
- Re-scans skip unchanged files (path + size + mtime). **Full verify** re-hashes everything.
- Vanished files are marked `missing` (or `inaccessible` if the folder/drive can't be read); history is kept.
- STL units are always "unknown". Volume is shown only for closed meshes. G-code comment values are unverified.
- 7Z and RAR are detected but not inspected.
- The server binds to 127.0.0.1. LAN access/authentication is not implemented yet.

## Development
```
python -m venv .venv && .venv/bin/pip install -r requirements.txt   # Windows: .venv\Scripts
.venv/bin/python -m pytest
.venv/bin/uvicorn app.main:create_app --factory --port 8765
```
Schema changes need an Alembic migration: `alembic -x db=data/forge.db revision --autogenerate -m "..."`.
A test fails if models and migrations drift.
