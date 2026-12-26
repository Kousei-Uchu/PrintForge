# Roadmap (owner's specification, kept here so it is not lost between sessions)

Status: **milestones 1 and 2 done (0.11.0, 0.12.0); milestone 3 in progress, slices 1, 2, 3a and 3b shipped (0.13.0, 0.14.0, 0.15.0, 0.16.0); 0.16.1 painted area, 0.17.0 paint carried into the plate, 0.18.0 per-variant painted-filament mapping, 0.19.0 owner-set joint range limits and saved poses, 0.19.1 fixes from the first real Bambu Studio slice (D46).** Each milestone ships as its own zip and is tested before the next starts.

## Milestones

- 0.30.0 (done): speed and layout pass, see D61.
- 0.31.0 (done): render scene part 1, see D62. 
- 0.34.0 (done): painted colours in renders, see D65.
- 0.35.0 (done): colour slots come from the model file, see D66. - 0.36.0 (done): grouping, see D67. 0.37.0 (done): real plate render, see D68. 0.38.0 (done): plate-first layout, see D69. 0.39.0 (done): joint detection rework, see D70. 0.40.0 (done): joints between separate objects are stored, confirmed and posed, see D71. Next: test models with other joint types (sliders, hinges not along x, y or z), then saved poses and the render scene for between-object joints.
- 0.33.0 (done): printed look, see D64.
- 0.32.0 (done): render scene part 2 (read back, poses, cameras, renders), see D63. The planned list is finished; what follows depends on your real-PC testing.
1. **Done (0.11.0).** Filament library + generated material with live editor preview; cost defaults, power table and conservativeness slider; per-printer slicer presets per filament; layer heights saved from slices.
2. **Done (0.12.0).** Additional Parts (below), with the stock ledger shaped for the future "mark assembled" step (D35).
3. **Assisted mode** (below): file picker, 3D viewer, part selection, joint detection, plate + slice, per-filament costing, colour-variant reuse.
   - **Slice 1 done (0.13.0):** product model (file + objects), file picker (top 10 + browse), 3D viewer with object list, colour slots, per-variant filament mapping, copy a variant's colours (D36).
   - **Slice 2 done (0.14.0):** plate for the product's objects, slicer + printer + profile choice, slice, per-colour-slot usage and cost, unfilled/placeholder/stale flags, slicer-settings double-check with copy-on-edit, colour-variant reuse of one slice with density rescale (D37). Everything-is-printed for now; not yet run against a real Orca/Bambu.
   - **Slice 3a done (0.15.0):** joint candidates (hinge/pin/axle, ball and socket, contact) between the parts of one object, shown in the viewer, confirmed/rejected/re-typed by the owner and kept across re-runs (D39); real Bambu Studio project reading: part names, non-printing parts, painted-colour warning (D38); Blender location + version probe (D40). Tuned on one real file (Busy Bobcat).
   - **Slice 3b done (0.16.0):** movement preview from the *confirmed* joints: hinges turn about their measured axis, ball joints about their centre (three angles), touching joints are rigid; sliders in the Assisted page move the parts in the viewer, with a choice of which part stays fixed (D41). Kinematic picture only: no range limits, no collision checks, poses are not saved yet.
   - **Range limits and saved poses done (0.19.0):** the owner sets a minimum and maximum angle per confirmed hinge or ball joint (0 = the file's own position), sliders and the API hold poses inside them, and a pose can be saved by name per object and re-applied later (D45).
   - **Next (3c):** pin-and-slot split links / chains / chainmail / sliding joints, collision checks, and using confirmed joints to decide which parts are printed loose vs assembled (how to decide is not settled; see the scratch notes in the master doc).
4. **Render scene + open-in-slicer** (below).
5. **Makerworld private upload** (the version after 4). No official upload API is known; research first, never use the owner's login cookies without saying so.

## Additional Parts (milestone 2)
A list of purchasable parts from other stores (name, image, link, stock count).
- Each part has several **purchase options**: `{quantity, total_cost, url}`. The owner chooses which option(s) cost is calculated from; `per_unit = total_cost / quantity`.
- A product has **part slots** (e.g. "Keyswitch", quantity 1x); each slot lists the part options allowed. A product can have several slots; a slot can have several part options.
- Slot cost = the **highest** per-unit price among the slot's part options (conservative), times the slot's quantity. Attributed to the slot in the cost breakdown.
- **Future (do not build yet): marking a variant "printed + assembled".** It will ask which part option was used per slot and decrease that part's stock by the slot quantity; restocking prompts follow. Build the parts and stock code so this is a thin addition: keep an append-only stock ledger and *unused* functions such as `consume_stock(part, qty, reason, variant)` and `restock(part, qty, ...)`, plus a `part_choice` on the variant-slot link.

## Assisted mode (milestone 3)
Beside the current automatic mode. Per product/variant:
1. Link a file (top 10 suggestions or the file picker).
2. Load it; ask which objects are **one product**. Split view: object list + 3D viewer (plates drawn like Orca/Bambu); click objects that belong to the product.
3. Auto-detect joints: ball-and-socket, hole-and-peg, axle-and-shaft, interlocking links, chainmail, print-in-place articulation, and halves of a split link (pin-and-slot) that must be connected, then linked to the neighbouring joint. Highlight suggestions; the owner clicks to confirm which parts connect. Forge generates the joints, lets the owner correct them and preview movement (a constraint-based kinematic preview, not physics).
4. Map each **colour slot** (the filaments the model needs) to a library filament; unfilled slots use the placeholder filament's defaults.
5. Put the non-assembled parts on their own plate; ask which slicer and printer; slice; read per-filament usage and time; calculate the cost per filament.
6. Double-check slicer settings with the owner; allow changes.
7. Optionally continue to the render scene.
8. **Colour variants:** mark variants that are the same model in a different colour; they reuse the saved metrics and only choose different filament mappings (grams rescaled by density when materials differ, flagged).

## Render scene and open-in-slicer (milestone 4)
- Position the product and set cameras with a Blender extension; save. Blender 5.3 on the same Windows machine as the 4080 Super; Cycles + denoise by default; headless `blender -b` with Forge's script on a copy, output to Forge's own data folder, confirmed plates only, one instance per product.
- Materials come from the filament library (saved recipe); a matching Blender material by name wins if the owner adds one. Per-variant renders for Shopify listing images (upload to Shopify is a separate, gated step).
- "Printed look": use the saved layer heights to fake layer lines and stepped slopes.
- **Open in slicer** button on each variant's expanded view: opens the variant's linked print file in its slicer with the filament presets linked to that variant and the chosen printer. For Orca, **always** use the *Orca Master Filament Preset* (a preset the owner has saved: the owner enters its path; show a guide on finding it). Via a generated temporary 3MF, the CLI, or whichever works.

## Answers already given by the owner
- Orca Master Filament Preset: saved preset, path entered by the owner, with a how-to-find-it guide.
- Bambu filament profile per filament: name **and** JSON, one per printer (Bambu groups them as it does).
- Power: separate average and max values (set by Forge), a slider with percent display/input and a hard watt value for how conservative to be.
- Error margins are added to cost; the filament margin replaces the old waste allowance.
- Colour slots = the filaments represented in the product's model file. The *placeholder filament* = default values used when a slot is unfilled.
- Different material on a reused slice: rescale by density ratio, flag it; every filament has a density field.
- Test files (an articulated model, one sliced 3MF from each of Orca and Bambu Studio) will be supplied later.
