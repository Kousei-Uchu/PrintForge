# Implementation Status

Last updated: 2026-12-16 (0.45.0: slices use the 3MF's own print settings)

## Phases
| Phase | Status |
|---|---|
| 0. Environment inspection & scaffolding | **Complete** (see caveats) |
| 1. Asset indexing | **Complete** (see caveats) |
| 2. Shopify | **Complete against a mock server; never run against a real store** |
| 3. Matching | **Complete (deterministic engine); AI-assisted matching waits for Phase 6** |
| 4. Slicers | **Complete against a fake slicer; never run with a real OrcaSlicer / Bambu Studio** |
| 5. Production intelligence | **Complete (estimates only); numbers unverified until a real slice is compared (D18/D20)** |
| 6. AI orchestration | **Complete against a scripted fake Ollama; never run against a real model (see Phase 6 limitations)** |
| 7. Full dashboard | **Complete for the spec's page list** (Dashboard, Agent, Products, Assets, Matching, Slicing, Production incl. printers/filaments, Analytics, Jobs, Settings); see Phase 7 notes |
| 8. Write-back & refinement | **Complete against a fake Shopify; never run against a real store.** History, audit, production report, performance check, packaging/startup scripts, and approved Shopify metafield write-back with definitions (D26, D27). The `.bat` scripts have never been run on Windows |

## Environment findings (Phase 0)
- Built in a Linux container: Python 3.13.18, no Windows, no GPU.
- Ollama at `http://192.168.1.154:11434`: **unreachable from the build environment**. Installed models and
  `qwen3-coder:30b` availability are **unverified**. The app reports this on `/api/health` and in the UI.
- OrcaSlicer / Bambu Studio: **not installed here**; detection logic exists (config path, PATH, default Windows
  locations) but is untested against real installs. No CLI flags have been verified or invented.
- No pre-existing Forge project was found.

## Implemented
- Project structure, config (YAML + `FORGE__SECTION__KEY` env overrides), SQLite (WAL, FK on) + SQLAlchemy 2 + Alembic.
- Structured JSON logging with secret redaction; audit log table, written by scans.
- FastAPI app: `/api/health`, `/api/settings` (read-only), `/api/assets/*` (list/filter/sort/page, detail, stats,
  duplicates, formats, inspect, scan start/list/get/cancel), static frontend.
- Extensible format registry (`config/file_formats.yaml`) with all spec extensions.
- Scanner: recursive, excluded dirs, symlink/junction skip, incremental (path+size+mtime), full-verify, resumable,
  cancellable, missing/inaccessible/excluded reconciliation, error recording, one-scan-at-a-time.
- Archives: ZIP, TAR, TAR.GZ/BZ2/XZ; nested to configurable depth (5); virtual paths; limits for entries, total size,
  entry size, compression ratio, nested size; path traversal, encryption, malformed, loops. 7Z/RAR detected only.
- Metadata: STL (binary/ASCII; bbox, area, volume, watertight, components), OBJ (basic), 3MF (units, counts, bbox,
  slice_info header), G-code (unverified hints). Everything else is explicitly "not inspected".
- SHA-256 streaming hashes, exact-duplicate detection (across archive boundaries).
- UI: Dashboard, Assets (filters, sort, paging, scan control, detail drawer), Settings, health chips.
- Scripts: setup/start/backup/reindex `.bat`.

## Phase 2 implemented
- Models/migration 0002: `products`, `variants` (SKU non-unique, nullable; decimal-safe price), `shopify_sync_runs`.
- Client: pinned API version in the URL, header auth, budget-aware throttling from `extensions.cost`, bounded retries
  (429 + Retry-After, THROTTLED, 5xx, network), auth/config errors that never contain the token.
- Sync: per-status cursor pagination, incremental watermark, variant follow-up pagination, adaptive page size,
  missing-product/variant tracking, cancel, interrupted-run recovery, audit entries.
- API: `/api/shopify/status`, `/api/shopify/validate`, `/api/products` (search, status, SKU, missing-SKU, sort, paging),
  `/api/products/{id}`, `/api/products/stats`, `/api/products/sync` + runs + cancel.
- UI: Products page (connection panel, sync controls with progress, filters, detail drawer), dashboard counts.

## Phase 5 implemented
- Migration 0005: `printers`, `filaments`, `print_statistics`, `production_costs`, `product_recommendations`.
- Statistics normalisation with per-measurement provenance, validation warnings and a configuration fingerprint; created
  atomically with every successful slice and never overwritten (history). Backfill endpoint for older jobs.
- Cost calculator (spec 11) in exact decimals: filament per slot, estimated electricity, machine depreciation +
  maintenance, labour, consumables, packaging, waste/failed-print allowance. Unknown = null (never zero), partial totals
  flagged, no currency conversion, immutable versioned cost rows with a full input snapshot.
- Product summaries (history, recommended configuration, cost-to-price vs Shopify variant prices, read-only),
  analytics (average time, material use, most expensive, products with a model but no print data), CSV/JSON export.
- API: `/api/printers`, `/api/filaments`, `/api/production` (+ `/calculate`, `/analytics`, `/export`, `/backfill`,
  `/products/{id}`, `/products/{id}/recommendation`). UI: Production page; printer/filament pickers on the Slicing form.
- Cost settings live in `config.yaml` under `production:` (editing in the UI arrives with Phase 7).

## Phase 5 limitations
- **All figures are slicer estimates and calculated costs; nothing is measured.** No printer telemetry, actual durations
  or actual spool consumption. Layer count is unknown. No per-object or per-plate cost split beyond totals.
- Statistics are `unverified` until you set `production.slicer_mapping_confirmed` after checking a real slice (D18).
- Filaments link to slicer slots only by order with matching counts; no automatic spool depletion; no currency conversion.
- Costs are per slice job (all plates). Use *units* for multi-item plates; no cost per Shopify variant.
- Analytics page in the nav is still a placeholder (Phase 7); basic analytics are on the Production page.

## Phase 4 implemented
- Migration 0004: `slicer_profiles`, `slice_jobs`. Config: `jobs.slice_timeout_seconds`, `jobs.probe_timeout_seconds`.
- Probe of the installed slicer (`--help`) reporting which documented flags it mentions; profile registry (full settings
  JSON, hash-pinned, never copied or modified); slice jobs run on a copy with documented flags only, timeout, cancel,
  crash recovery, audit entries; time/filament read back from the sliced 3MF's slice_info.config, null when absent.
- API `/api/slicing/*` (slicers, probe, profiles, jobs, cancel). UI: Slicing page (slicers, profiles, new job, jobs,
  job detail with exact command and slicer output) and a "Slice..." button in the asset drawer.

## Phase 4 limitations
- **No real slicer was available**: tested with `tests/fake_slicer.py`, which accepts only documented flags. Output
  location of `--export-3mf` and the slice_info.config key meanings are unconfirmed (DECISIONS D18).
- No G-code export or G-code statistics (not documented for the CLI). No thumbnails from the sliced 3MF.
- Models inside archives cannot be sliced; no batch slicing (queue per product comes with Phase 5/6); no automatic
  retry; printers and filament inventory are not modelled yet (Phase 5).

## Phase 3 implemented
- Migration 0003: `product_assets` (spec 15.4 + status/explanation), `product_match_states` (flags + last evaluated).
- Engine: token index candidate generation, 7 explainable signals + reserved AI signal, spec thresholds, duplicate
  collapsing, variant-aware SKU matches, idempotent re-runs, rejected/confirmed decisions preserved, optional gated
  auto-confirm (off by default). 3,000 products x 60,000 files matches in ~6 s.
- Decisions: confirm (with relationship type), reject, remove, manual link (also overrides a rejection), flags
  (no local model / made externally / excluded). All audited. One asset <-> many products and vice versa.
- API: `/api/matching` (review queue by tier), `/suggest`, `/stats`, `/{id}/confirm|reject|remove`, `/link`,
  `/products/{id}` (+ flag PUT/DELETE). Products/asset endpoints now show real match status and links.
- UI: Matching page (stats, tiers, candidate cards with "Why?" score breakdown, confirm/reject), product drawer with
  linked files, manual file search/link and flags, linked products in the asset drawer.
- LLM answer schema (spec 8.5) with validation; not yet called by anything.

## Phase 3 limitations
- Scoring weights are the spec's initial defaults and have **never been tried on your real catalogue**; expect to tune
  `matching:` in config (see DECISIONS D16). An SKU hit alone is "low confidence" by these weights.
- No model-metadata or image-similarity signals; no AI semantic signal yet (Phase 6).
- Matching runs synchronously in the request (fast, but not a persistent job until Phase 6).
- Archived/draft products are matched like active ones; there is no per-status filter yet.

## Phase 2 limitations
- **Never run against a real Shopify store.** Behaviour is verified against a fake that follows the documented schema.
  Unconfirmed items are listed in DECISIONS D12 (THROTTLED code, over-cost error text, status filter semantics).
- Not synced yet: metafields (needs scope/definition verification, Phase 8), product media beyond the featured image,
  inventory, collections. Description HTML is stored but not displayed.
- Variant `price` is the shop currency; multi-currency/market pricing is not modelled.
- Webhooks are not used; sync is manual (scheduled sync arrives with the job engine).

## Phase 6 (AI orchestration, job engine)
Implemented: persistent job engine (states, checkpoints, resume-after-restart, retry with backoff, cancel/pause/resume,
approvals, emergency stop); Ollama client (native `/api/chat`, tool calling probe); tool registry (43 tools, permission levels
with floors, schema-validated arguments, unknown arguments rejected); agent loop (one model step per job turn, approvals
persisted, loop/iteration/error limits, untrusted-text labelling); task types `slice_and_cost`, `bulk_slice`,
`recalculate_costs`, `scan_directory`, `shopify_sync`, `match_products`; file organisation (copy-only, allowed roots, never
overwrite); preference memory (allow-listed keys); API (`/api/agent/*`, `/api/jobs/*`, `/api/approvals/*`); Agent and Jobs pages.

## Phase 6 limitations (read these)
- **Reconstructed code.** The Phase 6 build log I continued from was truncated in two places (the job engine's claim/run/cancel/
  approval methods and the middle of the task types). I rewrote those from their call sites and the spec, then tested them;
  they are covered by `test_job_engine.py` and `test_agent_tasks.py`, but they are not the original text.
- **No real model has been used.** Tests use a scripted fake Ollama (`tests/fake_ollama.py`). They prove request shape, validation,
  approvals, limits and recovery, **not** that `qwen3-coder:30b` (or any model) picks tools well or passes the tool-calling check.
  First step on your machine: Agent page, pick the model, click *Check tool calling*.
- Ollama native API only; `openai_compatible_url` is configured but unused. Responses are not streamed (the UI polls).
- Scan, sync and match jobs wrap the existing managers; the older scan/sync buttons still use those managers directly.
- A turn waiting for approval survives restarts, but a tool that was mid-execution at the crash is reported as interrupted
  (mutating tools are not re-run).
- Job events stream via SSE only for one job (`/api/jobs/{id}/stream`); the UI uses polling.
- Not implemented: scheduled jobs, Analytics page, per-tool permission editing in the UI (use `agent.permissions` in config).

## Phase 7 notes
- New: Analytics page (`/api/analytics/overview`: catalogue funnel, print-time and material charts, costliest products, job outcomes),
  editable Settings, Dashboard with waiting approvals and recent jobs.
- Settings editing is limited to `production`, `agent`, `ai` (not `provider`) and some `jobs` fields. Overrides are stored in the
  database and re-applied at start-up; config.yaml is never rewritten. Folder roots, slicer programs, Shopify credentials and the
  database path are **deliberately not editable from the UI**. Changing `ai.base_url` or `jobs` values applies to new work at once;
  `jobs.worker_threads` needs a restart (not editable here).
- Printer/filament management remains on the Production page rather than a separate page.
- Charts are plain bars (no charting library). Not tried on Windows browsers or small screens.

## Phase 8 write-back (spec 7.5)
- Migration 0007 (`shopify_writeback_runs`, `shopify_metafield_state`), `app/services/shopify/writeback.py`, `/api/shopify/writeback/*`, task `shopify_writeback`, three agent tools (`get_shopify_writeback_status`, `preview_shopify_writeback`, `apply_shopify_writeback`), and a write-back panel on the Products page.
- Off by default; needs the config switch, your typed approval, and approval of each reviewed plan. Writes only the seven `forge.*` product metafields; never overwrites a value edited in Shopify (conflict, reported); compare-and-set on every update; unknown values skipped; slicer-derived values blocked until `slicer_mapping_confirmed`. Details in DECISIONS D26.
- Setup: token needs `write_products` in addition to `read_products`; set `shopify.write_back_enabled: true`, restart, open Products > Shopify write-back, approve, optionally *Create missing definitions*, *Preview plan*, review, approve.

## Phase 8 write-back limitations
- **Never run against a real Shopify store.** Behaviour is verified against a fake that implements compare-and-set and atomic `metafieldsSet`; items in D27 are unconfirmed. Try one product first.
- Product-level metafields only (no variant-level values, no per-variant configurations). Values describe the product's recommended configuration, per unit.
- No scheduled/automatic write-back and no webhook; no way to force-overwrite a conflict from Forge; existing definitions are never changed.
- A plan covers up to 2,000 products; the review table shows the first 200 rows.

## Phase 8 notes (earlier work)
- History page (`/api/history`, `/api/audit`): Shopify sync and scan runs with status and failure reasons; filterable audit trail.
- Printable production report (`/api/reports/production`), HTML-escaped; carries an "unverified statistics" warning until `slicer_mapping_confirmed`.
- `scripts/perf_check.py`: synthetic data only. At 20k products / 300k assets, page endpoints took 3-455 ms on the build machine; synchronous matching suggest grows roughly linearly (about 2 s at 2k x 20k, about 12 s at 10k x 100k), so use the `match_products` job for large catalogues. Real data may behave differently.
- `scripts/install_startup.bat`, `uninstall_startup.bat` (scheduled task at logon) and `scripts/package_release.py` (excludes config, .env, database, logs, tests). **The .bat scripts have never been run on Windows.**
- Forge is read-only toward Shopify unless write-back is enabled (see above).

## Phase 9: visual matching and plate analysis (0.10.0)
- Migrations 0008 (visual tables, variant weight) and 0009 (plate analyses, component quantity, cost `product_id`). Code: `app/services/vision/*`, `app/services/matching/evidence.py`, `app/services/plates/*`, routes `/api/matching/vision/*`, `/api/plates/*`, task `vision_match`, agent tools `analyse_plate` and `get_plate_analysis` (confirming a plate is not an agent tool), UI: Visual matching panel, thumbnails, plate panel in the slice job drawer.
- Design and caveats: DECISIONS D28-D30. **Never run against a real vision model, real Shopify weights, or real Bambu/OrcaSlicer project files.**
- Behaviour change: write-back now sends per-unit print time and filament (previously plate totals).
- Not built yet: saved renders of each plate item (to be discussed).

## Phase 10, milestone 1: filament library, cost defaults, layer heights (0.11.0)
- Migration 0010 (filament library columns, `filament_slicer_profiles`, `print_statistics.layer_heights_json`). Code: `app/services/filaments/material.py`, `app/api/routes/filaments.py`, `/api/production/power-preview`, `parse_layer_heights` in `app/services/slicing/cli.py`; UI: Filaments page, Settings > Electricity.
- Design and caveats: DECISIONS D31-D34. Owner's full specification for the remaining milestones: `ROADMAP.md`.
- Behaviour change: the cost model has built-in defaults (calculation_version 2); defaults that stand in are listed on the cost record.
- Browser-checked in headless Chromium: the Filaments editor (preview, save, presets) and the Settings power panel (slider, save, reload). Not run: Blender, real Bambu/Orca files, Windows.
- Not built from the spec for this milestone: a generated step-wedge test print for measuring filament properties.

## Phase 10, milestone 2: additional parts (0.12.0)
- Migration 0011 (parts, part options, stock ledger, product part slots, slot parts, variant part choices (unused), `production_costs.parts_cost`). Code: `app/models/parts.py`, `app/services/parts/service.py`, `app/api/routes/parts.py`, cost component `parts` in `app/services/production/costs.py`, agent tools `list_parts` and `get_product_parts_cost`; UI: Parts page and a part-slot panel in the Products drawer.
- Design and caveats: DECISIONS D35 (including the documented, unbuilt "mark printed + assembled" stock flow; `consume_stock`, `restock` and `variant_part_choices` exist but nothing calls them).
- Browser-checked in headless Chromium (create part, options, stock, slot, cost). Not run: Windows.

## Phase 10, milestone 3, slice 1: assisted mode basics (0.13.0)
- Migration 0012 (`product_models`, `colour_slots`, `variant_colour_maps`). Code: `app/models/product_model.py`, `app/services/assisted/{geometry,service}.py`, `app/api/routes/assisted.py`, `plates.service.project_for_asset`; UI: Assisted page (`assisted.js`, `viewer.js`).
- Design and limits: DECISIONS D36. Not built in this slice: joints, assembled/unassembled plates, assisted slicing and costing, settings double-check, agent tools.

## Phase 10, milestone 3, slice 2: assisted slicing and costing (0.14.0)
- No migration. Code: `app/services/assisted/{plate,review,slicing}.py`, `geometry.load_objects` (full-resolution read split out of `read_scene`), `production.statistics.build_statistics` (per-slot mapping for assisted jobs), `production.service.calculate_for_statistics` (`extra_inputs`, `extra_notes`, a slot may map to no filament), routes in `app/api/routes/assisted.py`; UI: step 6 of the Assisted page (`assisted_slice.js`).
- Design and limits: DECISIONS D37. The generated plate 3MF's `extruder` metadata and the settings-review key names are **unverified against a real Orca Slicer / Bambu Studio**; a slice that ignores the colour slots is detected and warned about, not prevented. One plate only. Everything in the product is printed until joint detection (slice 3).

## Phase 10, milestone 3, slice 3a: joint candidates, real project reading, Blender probe (0.15.0)
- Migration 0013 (`product_joints`). Code: `app/services/assisted/{joints,joint_service}.py` (detector: numpy + scipy), `geometry.load_objects` (parts, non-printing parts, paint counts, project info), `app/models/product_model.ProductJoint`, joint routes in `app/api/routes/assisted.py`, `environment.detect_blender/probe_blender`, `POST /api/blender/probe`; UI: panel 3b (`assisted_joints.js`) and joint markers in `viewer.js`; header chip for Blender.
- Design and limits: DECISIONS D38 (real file, paint), D39 (joints), D40 (Blender). Joint thresholds were tuned on **one** real file; the score is a rank, not a probability; confirmed joints are not yet used (no movement preview, no assembled/loose split, plate still prints everything). Painted colours are counted and warned about, not carried into the generated plate. Blender: executable and `--version` only; no script has run under it.
- Checked on the real Busy Bobcat 3MF (50 MB, 567k triangles): scene read 4 s, joint search 0.4 s, driven through the UI in headless Chromium (pick, save model, find joints, confirm, reject, re-type, markers drawn); all 14 pages swept for JS errors: none.

## Not implemented / known limitations
- Windows behaviour untested (drive discovery, `.bat` scripts, path case handling, junction detection).
- LAN authentication/CSRF (D11). Do not expose beyond localhost.
- 7Z/RAR inspection; thumbnails; OBJ volume/watertight; 3MF build-item transforms ignored in bbox.
- Filesystem `created_at` is only populated where the OS provides birth time.
- DOS timestamps in ZIP entries are treated as UTC.
- Performance on multi-TB drives is unmeasured; scanning is single-threaded by design.
- Scan state is not yet in the Phase 6 job engine (D2). No pause/resume beyond cancel + incremental re-run.
- Browser UI: Dashboard, Products, Assets, Settings, Matching and Slicing and Production (with a fake slicer, `tests/e2e/ui_smoke_slicing.py`, `ui_smoke_production.py`) load without JS errors and the match/confirm flow works
  in headless Chromium on Linux (`tests/e2e/ui_smoke.py`, run by hand, not part of pytest). Not tried on Windows browsers.

## Tests
**0.15.0:** 107 tests pass (the 89 from 0.14.0 plus 6 joint-detector unit tests on synthetic pin/sleeve/ball shapes, 7 joint API tests, 5 Blender detection/probe tests), shipped as `forge-0.15.0-tests.zip`. The 0.10.0 suite is still not available. The synthetic shapes only prove the code agrees with itself; the real-file numbers are in D39.

**0.14.0:** 89 tests pass (the 75 from 0.13.0 plus 6 plate-layout/3MF tests and 8 assisted-slicing tests run against `tests/helpers/fake_slicer.py`), shipped as `forge-0.14.0-tests.zip`. The 0.10.0 suite is still not available.

**0.13.0:** 75 tests pass (the 60 from 0.12.0 plus 6 viewer-geometry, 8 assisted-API and 1 migration 0012 test), shipped as `forge-0.13.0-tests.zip`. The 0.10.0 suite is still not available.

**0.12.0:** 60 tests pass (the 44 from 0.11.0 plus 16 for parts: unit cost and ledger rules, API, product slots, the cost record's parts component, agent tools), shipped as `forge-0.12.0-tests.zip`. The 0.10.0 suite is still not available.

**0.11.0:** the 0.10.0 test files were not in the zip handed over (the release zip excludes `tests/`), so that suite was NOT re-run. This session's tests (`tests/`, shipped as `forge-0.11.0-tests.zip`): 44 pass (cost model and cost service, material, filament API, power settings, layer heights, migrations vs models). Details in D34.

Previous status (0.10.0): `pytest`: **224 passed, 0 failed** (includes 27 visual-matching and 16 plate-analysis tests; the earlier 180 are listed below). Real Ollama/Shopify/slicer/Windows not run. in this tree: the Phase 1-5 suites (159: formats, paths, hashing, metadata, archive safety, scanner, Shopify client/sync/API, matching, slicing, production, migrations-match-models) plus 21 Phase 8 write-back tests (gates, planning, apply, conflicts, compare-digest race, currency, definitions, scope failure, resume, agent tools).
**Gap:** the earlier status listed 72 Phase 6 tests (job engine, agent loop, task types) and history/report tests (235 total). Those test files were not in the 0.8.0 zip supplied for the write-back work, so they were NOT re-run here; run them from your own tree. (Unit: formats, paths, hashing, metadata, archive safety; integration: scanner
workflow A including incremental/missing/inaccessible/full-verify/cancel/recovery, API, migrations-match-models).
A live uvicorn smoke test (health, scan, stats, index page) also passed.
Not run: real Ollama, real Shopify, real slicer, Windows. Browser smoke (by hand): `tests/e2e/ui_smoke_writeback.py` passes (approve, create definitions, preview, apply in headless Chromium against the fake Shopify). `ui_smoke_agent.py` was not re-run here.

## Outstanding decisions
1. Confirm the scan roots and `allowed_write_roots` for the real machine (defaults are `D:/Forge Library`).
2. Whether to implement 7Z (py7zr) / RAR (needs unrar tool) support.
3. Run a first real sync with a read_products token and report any discrepancy with D12.
4. Point `slicers.orcaslicer.executable` at your install, click *Check installed version* on the Slicing page, register full
   settings JSONs, run one real slice and tell me if the time/filament numbers match the slicer's GUI (D18).
6. Fill in `production:` in config.yaml (tariff, labour, etc.), add your printers and filaments (net spool weight!), and
   check one cost by hand. Set `slicer_mapping_confirmed: true` once the slicer numbers match.
7. Review real match suggestions and tell me where scores feel too high/low so the weights can be tuned (D16).

## Phase 10, milestone 3, slice 3b: movement preview (0.16.0)
- No migration. Code: `app/services/assisted/kinematics.py` (pure numpy: tree building, poses), `joint_service.kinematic_summary/pose_object`, two routes in `api/routes/assisted.py`, `viewer.js` (`setPose`, per-part ranges), movement panel at the bottom of `assisted_joints.js`.
- Tests: 12 unit (`tests/unit/test_kinematics.py`) + 5 API (`tests/integration/test_assisted_kinematics.py`). UI driven in headless Chromium; all 14 pages swept, no JS errors.
- 0.16.1: painted surface area by filament (D42, `paint_area`), 3 tests (127 total); movement preview and joint search checked on the real Busy Bobcat (torso root, 5 driven joints, 9 degrees of freedom, no loops).
- 0.17.0: painted colours carried into the generated plate (D43): `geometry.load_objects(paint_out=)`, `plate.make_item(paint=)`, `slicing._apply_paint_slots` (project filaments become extruders 1..N), 9 new tests (136 total). Real Busy Bobcat: all 198,094 codes written in source order, 4 project filaments. Not verified in a real Orca/Bambu Studio.
- 0.18.0: per-variant mapping of the painted project filaments (D44, migration 0014, `variant_paint_maps`, `PUT .../paint-colours`, panel in Assisted page), 1 new test (137 total). Driven in headless Chromium on the real bobcat; all pages swept.
- 0.19.0: owner-set joint range limits (`product_joints.limit_min_deg/limit_max_deg`) and saved poses (`product_poses`), migration 0015, `kinematics.clamp_values`, `joint_service.save_pose/list_poses/delete_pose`, routes `GET/PUT /api/products/{id}/poses`, `DELETE /api/poses/{id}`, limit fields on `PATCH /api/joints/{id}`, panel changes in `assisted_joints.js` (D45). 5 new tests (142 total). UI driven in headless Chromium on a synthetic hinge.
- 0.19.1: first real Bambu Studio 02.09 slice (D46): unpainted surface of painted objects uses the object's own `extruder` from the file (was a wrong default of 1); G-code layer comments in the real `; CHANGE_LAYER` / `; Z_HEIGHT:` / `; LAYER_HEIGHT:` form are read; gcode-only 3MFs are flagged as having no geometry; Blender detection scans the `Blender Foundation` folders. 6 new tests (148 total).
- 0.19.2: Orca Master Filament Preset path setting + health check (D47); nothing consumes it yet. 3 new tests (151 total).
- 0.20.0: parts printed loose (D48): per-object `loose_parts`, API, plate split into assembled rest + loose pieces. 4 new tests (155 total). No UI yet.
- 0.21.0: negative parts (holes) are written into the generated plate for the slicer to subtract (D49), component layout copied from a real Bambu Studio project; unverified in a slicer. 3 new tests (158 total).\n- 0.22.0: loose parts can be ticked in the Assisted page (D50); browser-checked on a synthetic model, no new Python tests.
- 0.23.0: print orientation of loose parts (D51: file/auto/flip/sides, dropdown in the page); nested-without-contact analysis + "Suggest loose parts" (D52). 10 new tests (168 total). Browser-checked on a synthetic model; real bobcat run through the analysis (suggests the head only).
- 0.24.0: shells + structure (chain/tree/mesh, order, attachments) with a "Show structure" button (D54); printed-size fix for joint detection and the new analyses (D54); Blender auto-find with a clickable chip (D53.1). 11 new tests (179 total). Real snake and chainmail checked; browser-checked on a synthetic model.
- 0.25.0: shells are parts (D55): a one-mesh chain/snake/mail is split into one part per link so joints, loose parts and suggestions work on it; many-pieces guard for joints. 5 new tests (184 total).
- 0.26.0: spool photo scan (D56): vision model reads the label, web search checks the product, every value has a source and web values must be quoted from the page; draft only, owner reviews. 11 new tests (195 total). Untested with a real model or the real web.
- 0.27.0: open in slicer + import the slicer's numbers + Orca master preset finder (D57); slice queue + slicer chosen from the file's saving application + richer 3MF metadata (D58). 12 new tests (207 total). Untested with a real slicer.
- 0.28.0: library clean-up (D59): print-file classification by name and contents, 3MF origin and filament data for every asset, project grouping with newest-copy choice, background analyser, Projects review page, view filters. 14 new tests (221 total) incl. an 8,000-asset timing. Migration 0016.
- 0.29.0: Python scripting interface (D60): `forge` module, separate-process runner with limits, validated dry-run/apply actions, guarded and undoable file moves, in-app editor with context-aware completion and checking, saved scripts, ten examples. Migration 0017. 18 new tests (239 total).
- 0.30.0: speed and layout pass (D61): health checks in parallel and cached, parallel hashing in scans, worker limits from CPU and memory, SQLite cache settings, the missing Assets thumbnail route (drawn on demand, cached), grouped navigation, keyboard shortcuts, shared and remembered requests in the browser. No migration. 12 new tests (251 total).
- 0.31.0: render scene part 1 (D62): Blender builds the product's scene (parts, joint pivots with limits, slot materials) from the saved model; panel 7 in Assisted mode; build in the background, kept in the data folder, never overwritten without confirmation. Tried with Blender 5.0.1 only. No migration. 5 new tests (256 total with the real-Blender one skipped unless FORGE_TEST_BLENDER is set).
- 0.32.0: render scene part 2 (D63): read cameras and pose back from the saved .blend, per-variant Cycles renders (camera, pose, size, samples, background, optional GPU), gallery in Assisted step 8, `product_cameras` table (migration 0018), `render` config section. Pose conventions checked against the movement preview with real Blender 5.0.1. Not built: printed layer look, library materials by name. See D63.
- 0.33.0: printed look (D64): renders can add layer lines from the product's latest saved layer heights, following each part's print orientation; scenes tag each part's layer direction. No migration. 3 new tests (264 total).
- 0.42.0: product collections, download sources, start Assisted mode from a file, ball-and-socket connections (D74): migrations 0022 and 0023, `asset_indexer/single.py`, `matching/reverse.py`, `assisted/connect_joints.py` and `connect_service.py`, `ProductConnection`, `assisted_file_first.js`, `assisted_connections.js`, scene spec and Blender hook for saved connections. New tests in `tests/unit/test_connections.py`. Not run: the Blender hook, macOS and Linux source reading.
- 0.43.0: Assisted mode as a four-stage flow, Slice never locked behind a plan check, file choice also links the file, slicer presets and printers found automatically (D75): no migration.
- 0.40.0: ball and socket between separate objects is stored, confirmed and posed (D71): migration 0020 (`product_joints.object_b_id`, `assembly_json`), `assisted/between.py`, `mating.open_side`, `joint_service._store_between/pose_between`, route `POST /api/products/{id}/kinematics/pose-between`, `setAssembly` in both viewers, panel section in step 3b. 5 new unit tests in `tests/unit/test_between_objects.py`; driven in headless Chromium on a synthetic ball-and-socket 3MF only (the Australian Shepherd file was not attached).
- 0.39.0: joint detection: pin-and-bore search, inlaid shells merged, one result per part pair, ball and socket between separate objects (D70)
- 0.38.0: Assisted page is a sidebar of collapsible steps beside one large plate view (D69)
- 0.37.0: WebGL2 plate viewer with painted colours and click-to-select (D68)
- 0.36.0: identical copies grouped per plate, shells folded, suggested product set per plate, connection check summarised (D67)
- 0.35.0: colour slots come from the model file; placeholders are hidden generated filaments (D66)
- 0.34.0: painted colours in the render scene (D65): per-triangle paint becomes one material per project filament, recoloured per variant from the paint-colour mapping. No migration. 3 new tests (267 total).
- Not built: collision checks, sliding joints, chains/split links, assembled-vs-loose plate (3c). Not checked on the real bobcat this session (it was not attached).


## 0.49.0 - Slice the owner's own 3MF, engine choice, per-plate slicing, switch rule

- **1:1 copy of the 3MF** instead of a rebuilt plate (D80); falls back to a built plate with a stated reason.
- **Slicer override**: auto (default) / Bambu Studio / OrcaSlicer in Settings and per job (Assisted page, queue, Autopilot). Auto: Orca files to Orca, Bambu files to Bambu, unknown files Bambu first, other slicer as back-up (D82).
- **Per-plate slicing**: one run per plate; a failing plate is named, others still produce G-code.
- **Editable switch rule** `slicing.switch_rule` (default `(purged_amount + tower_amount) > (total_amount * 0.25)`), measured from G-code (D81), safe expression evaluator, editable in Settings.
- **Failure explanations** for known slicer exit codes; Orca "-1" values fixed in the copy sent to Orca.
- **Verified:** unit suite passes (fake Bambu/Orca slicers: copy, per-plate runs, merge, fall-back, switch rule, engine order, safe-rule rejection). **NOT verified:** a run with real Bambu Studio / OrcaSlicer (none here); Orca's G-code tower/purge markers against a full Orca file; the Settings and Assisted UI in a browser; the `.ps1` updater on Windows (no PowerShell here).

## 0.49.1 - Ask the owner
- `ask_owner` tool + answer box on approval cards (D83). Unit tests pass (59). Not tried with a real model or browser.

## 0.49.2 - Assisted slice as agent/MCP tools
- `get_assisted_model`, `plan_assisted_slice`, `start_assisted_slice` (approval) (D84). Unit tests pass (61).
