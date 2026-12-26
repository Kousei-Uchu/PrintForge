"use strict";
/* Assisted mode, slice 2: plate plan, settings double-check, slice, per-colour-slot usage and per-variant cost from one slice.
   Depends on assisted.js (the `asst` state) and slicing.js (fmtDuration, sliceStatusTag, slicerSyncAll).

   0.43.0: Slice is never locked. The plan is worked out for you in the background every time something changes and is shown as one line you can
   open; it used to be a separate "Check the plan" button that had to be pressed again after every edit (and that stayed locked for good unless a
   machine AND a process profile were chosen). Printer, slicer and profiles are remembered between products and visits. */

const ASL_PREFS = "forge.asl.prefs.v2";           // v2 (0.49.0): "auto" is the default slicer; older saved choices are not carried over
const asl = { slicerFor: null, slicerWhy: "", queueTimer: null, slicer: "auto", printer: "", machine: "", process: "", ref: "", exclude: new Set(), plan: null, planErr: null,
  planTok: 0, planTimer: null, profiles: [], printers: [], job: null, poll: null, units: 1, msg: "", hasCurrent: false, running: false, token: 0, productFor: null, planOpen: false, moreOpen: false, syncMsg: "" };
try { const pr = JSON.parse(localStorage.getItem(ASL_PREFS) || "{}"); ["slicer", "printer", "machine", "process"].forEach((k) => { if (typeof pr[k] === "string") asl[k] = pr[k]; }); } catch (_) { /* no saved choices */ }
function aslSavePrefs() { try { localStorage.setItem(ASL_PREFS, JSON.stringify({ slicer: asl.slicer, printer: asl.printer, machine: asl.machine, process: asl.process })); } catch (_) { /* private mode */ } }

function aslMoney(v, cur) { return v === null || v === undefined ? "-" : `${esc(Number(v).toFixed(2))} ${esc(cur || "")}`; }
function aslG(v) { return v === null || v === undefined ? "-" : `${esc(Number(v).toFixed(1))} g`; }

// Keep the remembered choices only while they still exist, and fill in what can be worked out: the only printer, the printer's own machine profile,
// the only process profile.
function aslFixSelection() {
  const has = (list, id) => list.some((x) => String(x.id) === String(id));
  const pf = (kind) => asl.slicer === "auto" ? [] : asl.profiles.filter((p) => p.slicer === asl.slicer && p.kind === kind);
  if (asl.printer && !has(asl.printers, asl.printer)) asl.printer = "";
  if (!asl.printer && asl.printers.length === 1) asl.printer = String(asl.printers[0].id);
  const pr = asl.printers.find((p) => String(p.id) === String(asl.printer));
  if (asl.machine && !has(pf("machine"), asl.machine)) asl.machine = "";
  if (asl.process && !has(pf("process"), asl.process)) asl.process = "";
  if (!asl.machine && pr && pr.slicer_profile_id && has(pf("machine"), pr.slicer_profile_id)) asl.machine = String(pr.slicer_profile_id);
  if (!asl.machine && pf("machine").length === 1) asl.machine = String(pf("machine")[0].id);
  if (!asl.process && pf("process").length === 1) asl.process = String(pf("process")[0].id);
}

async function asstRenderSlice() {
  const box = document.getElementById("as-slice");
  if (!box) return;
  const d = asst.model, tok = ++asl.token;
  if (!d || !d.model) { box.innerHTML = '<div class="muted">Choose the objects and press Save product model first.</div>'; asl.plan = null; return; }
  if (asl.productFor !== asst.product.id) {          // choices that only make sense for one product start fresh for each
    asl.productFor = asst.product.id; asl.exclude = new Set(); asl.plan = null; asl.planErr = null; asl.hasCurrent = false;
    asl.ref = String(((d.variants || []).find((v) => (v.paint_colours || []).some((c) => c.filament) || (v.colours || []).some((c) => c.filament)) || {}).id || "");
  }
  const [printers, profiles] = await Promise.all([api("/api/printers", { ttl: 30000 }), api("/api/slicing/profiles", { ttl: 30000 })]);
  if (tok !== asl.token) return;                      // a newer draw has started
  asl.printers = printers.items; asl.profiles = profiles.items;
  if (asl.slicerFor !== asst.product.id) {            // preselect the slicer that saved the file (D58), once per product
    asl.slicerFor = asst.product.id;
    try { const ds = await api(`/api/assisted/products/${asst.product.id}/default-slicer`); const au = ds.auto; asl.slicerWhy = asl.slicer === "auto" && au && au.primary ? `Auto: ${au.reason}${au.fallback ? "; back-up " + au.fallback : ""}` : (ds.reason || ""); } catch (e) { asl.slicerWhy = ""; }
    if (tok !== asl.token) return;
  }
  // Nothing set up at all: look in the slicer's own folders once per browser session instead of asking for paths.
  if (!asl.profiles.length && !asl.printers.length && !asl.syncing) {
    let seen = false;
    try { seen = !!sessionStorage.getItem("forge.asl.autosync"); sessionStorage.setItem("forge.asl.autosync", "1"); } catch (_) { /* no storage */ }
    if (!seen) { aslSyncPresets(true); return; }
  }
  aslFixSelection(); aslSavePrefs();
  const pf = (kind) => asl.slicer === "auto" ? [] : asl.profiles.filter((p) => p.slicer === asl.slicer && p.kind === kind);
  const opt = (items, sel, blank) => `<option value="">${blank}</option>${items.map((x) => `<option value="${x.id}" ${String(x.id) === String(sel) ? "selected" : ""}>${esc(x.name)}</option>`).join("")}`;
  const needSetup = !asl.printers.length || !pf("machine").length || !pf("process").length;
  box.innerHTML = `<div class="panel">
    ${asl.syncMsg ? `<div class="as-note">${asl.syncMsg}</div>` : ""}
    ${needSetup ? `<div class="as-note warn">${!asl.printers.length ? "No printer is set up. " : ""}${!pf("machine").length || !pf("process").length ? `No ${esc(asl.slicer)} machine/process profiles are set up, so Forge will use the print settings saved inside the 3MF file (or the slicer's defaults if the file has none). ` : ""}
      <button id="asl-sync">Find my printers and profiles</button> <span class="muted">reads the presets saved in your slicer; nothing there is changed</span></div>` : ""}
    <div class="as-row">
      <label>Printer <select id="asl-printer">${opt(asl.printers, asl.printer, "(none chosen)")}</select></label>
      <label>Slice with the filaments of <select id="asl-ref"><option value="">placeholders only</option>${d.variants.map((v) => `<option value="${v.id}" ${String(v.id) === String(asl.ref) ? "selected" : ""}>${esc(v.title || v.id)}</option>`).join("")}</select></label>
    </div>
    <div class="as-go"><button class="primary big" id="asl-go" ${asl.running ? "disabled" : ""}>${asl.running ? "Slicing..." : "Slice"}</button><span id="asl-msg" class="muted">${esc(asl.msg)}</span></div>
    <div id="asl-summary" class="as-sum"></div>
    <details class="asl-more" id="asl-more" ${asl.moreOpen ? "open" : ""}><summary>Slicer, profiles and other options</summary>
      <div class="as-row">
        <label>Slicer <select id="asl-slicer"><option value="auto">Auto (from the file)</option><option value="bambu_studio">Bambu Studio only</option><option value="orcaslicer">OrcaSlicer only</option></select></label>
        <label>Machine profile <select id="asl-machine">${opt(pf("machine"), asl.machine, "(the file's own settings)")}</select></label>
        <label>Process profile <select id="asl-process">${opt(pf("process"), asl.process, "(the file's own settings)")}</select></label>
      </div>
      <div class="muted" id="asl-why">${esc(asl.slicerWhy)}</div>
      <div class="toolbar" style="margin-top:8px"><span>Leave off this plate:</span>${d.model.objects.map((o) => { const ob = asst.scene && asst.scene.objects.find((x) => x.object_id === o.object_id);
        return `<label style="margin-right:8px"><input type="checkbox" data-aexcl="${o.object_id}" ${asl.exclude.has(o.object_id) ? "checked" : ""}> ${esc(ob ? ob.name : "object " + o.object_id)}</label>`; }).join("")}</div>
      <div class="toolbar"><button id="asl-open" title="build the plate with your presets and open it in the slicer's own window">Open in slicer</button>
        <button id="asl-queue" title="add this product to the slice queue with these settings">Add to slice queue</button>
        <button class="ghost" id="asl-sync2" title="read the presets saved in your slicer again">Re-read my slicer presets</button></div>
      <details><summary class="muted">I sliced it in the slicer myself: bring the numbers back</summary>
        <input id="asl-import-path" placeholder="path of the sliced file (File > Export > Export plate sliced file)" style="width:420px"> <button id="asl-import">Import</button></details>
      <div id="asl-orca" class="muted" style="margin-top:6px"></div><div id="asl-open-out"></div>
    </details>
    <div id="asl-plan-out"></div><div id="asl-job"></div><div id="asl-results"></div><div id="asl-queue-box"></div></div>`;
  document.getElementById("asl-slicer").value = asl.slicer;
  const bind = (id, key) => document.getElementById(id).onchange = (e) => {
    asl[key] = e.target.value; asl.syncMsg = "";
    if (key === "slicer") { asl.machine = asl.process = ""; }
    if (key === "printer") asl.machine = "";            // the printer's own machine profile is filled in again
    asl.plan = null; aslSavePrefs(); asstRenderSlice();
  };
  bind("asl-slicer", "slicer"); bind("asl-printer", "printer"); bind("asl-machine", "machine"); bind("asl-process", "process"); bind("asl-ref", "ref");
  document.getElementById("asl-more").ontoggle = (e) => { asl.moreOpen = e.target.open; };
  box.querySelectorAll("[data-aexcl]").forEach((c) => c.onchange = () => { const id = Number(c.dataset.aexcl); if (c.checked) asl.exclude.add(id); else asl.exclude.delete(id); asl.plan = null; asstRenderSlice(); });
  document.getElementById("asl-go").onclick = aslStart;
  document.getElementById("asl-open").onclick = aslOpen;
  document.getElementById("asl-queue").onclick = aslQueueAdd;
  document.getElementById("asl-import").onclick = aslImport;
  const s1 = document.getElementById("asl-sync"); if (s1) s1.onclick = () => aslSyncPresets(false);
  document.getElementById("asl-sync2").onclick = () => aslSyncPresets(false);
  aslOrcaStatus();
  aslLoadQueue();
  if (asl.plan) { aslShowSummary(); aslShowPlan(); } else aslAutoPlan();
  aslLoadResults();
}

// One click: read every preset saved in the slicers' own folders, make full copies, register them, make a printer from each machine profile.
async function aslSyncPresets(quiet) {
  asl.syncing = true;
  const box = document.getElementById("as-slice");
  if (box && !quiet) { const m = document.getElementById("asl-msg"); if (m) m.textContent = "Reading your slicer presets..."; }
  try { const r = await slicerSyncAll(); asl.syncMsg = r.html; }
  catch (e) { asl.syncMsg = `<span class="tag bad">${esc(e.message)}</span>`; }
  asl.syncing = false; asl.plan = null; apiForget();
  asstRenderSlice();
}

function aslBody() {
  return { slicer: asl.slicer, printer_id: asl.printer ? Number(asl.printer) : null, machine_profile_id: asl.machine ? Number(asl.machine) : null,
    process_profile_id: asl.process ? Number(asl.process) : null, reference_variant_id: asl.ref ? Number(asl.ref) : null, exclude_object_ids: [...asl.exclude] };
}

// The plan is worked out in the background; it is information, never a lock.
function aslAutoPlan() {
  clearTimeout(asl.planTimer);
  const tok = ++asl.planTok;
  const sum = document.getElementById("asl-summary");
  if (sum) sum.innerHTML = '<span class="muted">Checking the plate...</span>';
  asl.planTimer = setTimeout(async () => {
    if (!asst.product) return;
    let plan = null, err = null;
    try { plan = await api(`/api/assisted/products/${asst.product.id}/slice-plan`, { method: "POST", body: aslBody() }); } catch (e) { err = e.message; }
    if (tok !== asl.planTok || !document.getElementById("asl-summary")) return;
    asl.plan = plan; asl.planErr = err; aslShowSummary(); if (plan) aslShowPlan(); else { const o = document.getElementById("asl-plan-out"); if (o) o.innerHTML = ""; }
  }, 250);
}

const ASL_NAMES = { bambu_studio: "Bambu Studio", orcaslicer: "OrcaSlicer" };
function aslEngineLine(e) {     // 0.49.0: what will actually run
  const bits = [`${ASL_NAMES[e.primary] || e.primary} first (${e.reason})`];
  if (e.fallback) bits.push(`${ASL_NAMES[e.fallback]} if it fails${e.rule_applies ? " or when the switch rule says so" : ""}`);
  bits.push(e.native ? `a copy of your 3MF, plate${e.plates.length === 1 ? "" : "s"} ${e.plates.join(", ")}${e.per_plate ? " one at a time" : ""}` : `a built plate (${e.native_reason || "the file cannot be copied"})`);
  return bits.join(" - ");
}

function aslShowSummary() {
  const sum = document.getElementById("asl-summary"), p = asl.plan;
  if (!sum) return;
  if (!p) { sum.innerHTML = `<span class="tag bad">${esc(asl.planErr || "the plate could not be worked out")}</span>`; return; }
  const checks = p.review.checks || 0, warns = (p.warnings || []).length;
  sum.innerHTML = `${p.plate.pieces} piece(s) on a ${p.plate.bed_mm[0]} x ${p.plate.bed_mm[1]} mm bed${p.plate.bed_assumed ? ' <span class="tag warn">bed size assumed</span>' : ""}
    ${(p.file_settings && p.file_settings.used && (!asl.machine || !asl.process)) ? `<span class="tag ok" title="${esc([p.file_settings.printer, p.file_settings.process].filter(Boolean).join(" / "))}">settings from the 3MF file</span>` : p.using_defaults ? '<span class="tag warn">slicer default settings</span>' : '<span class="tag ok">your profiles</span>'}
    ${checks ? `<span class="tag warn">${checks} setting(s) to look at</span>` : '<span class="tag ok">settings look right</span>'}${warns ? ` <span class="tag">${warns} note(s)</span>` : ""}
    ${p.engine ? `<div class="muted" id="asl-engine">${esc(aslEngineLine(p.engine))}</div>` : ""}
    <a href="#" id="asl-details">${asl.planOpen ? "hide details" : "details"}</a>`;
  document.getElementById("asl-details").onclick = (e) => { e.preventDefault(); asl.planOpen = !asl.planOpen; aslShowSummary(); aslShowPlan(); };
}

function aslShowPlan() {
  const p = asl.plan, out = document.getElementById("asl-plan-out");
  if (!out) return;
  if (!p || !asl.planOpen) { out.innerHTML = ""; return; }
  const verdict = (r) => r.verdict === "ok" ? '<span class="tag ok">ok</span>' : r.verdict === "check" ? '<span class="tag warn">check</span>' : '<span class="tag">not in file</span>';
  out.innerHTML = `<div class="panel">
    <h3>Plate</h3>
    <table><thead><tr><th>Extruder</th><th>Colour slot</th><th>Objects</th><th>Filament</th><th>Slicer profile</th></tr></thead><tbody>${p.slots.map((s) => `<tr>
      <td>${s.extruder}</td><td>${esc(s.name)}</td><td>${s.object_ids.length}</td>
      <td>${s.filament ? `<span class="swatch" style="background:${esc(s.filament.colour_hex || "#999")}"></span> ${esc(s.filament.name)} <span class="tag">${esc(s.filament_source)}</span>` : '<span class="tag warn">none known</span>'}</td>
      <td>${s.filament_profile ? esc(s.filament_profile.name) : '<span class="muted">-</span>'}</td></tr>`).join("")}</tbody></table>
    ${p.warnings.map((w) => `<div class="tag warn" style="display:block;margin:4px 0;white-space:normal">${esc(w)}</div>`).join("")}
    <h3>Slicer settings ${p.review.checks ? `<span class="tag warn">${p.review.checks} to look at</span>` : '<span class="tag ok">nothing looks off</span>'}</h3>
    <div class="muted">${esc(p.review.note)}</div>
    ${p.review.sections.map((sec, si) => `<div style="margin:8px 0"><b>${esc(sec.title)}</b>${sec.note ? `<div class="muted">${esc(sec.note)}</div>` : ""}
      ${sec.rows.length ? `<table><tbody>${sec.rows.map((r, ri) => `<tr><td style="width:34%">${esc(r.label)}</td>
        <td>${r.kind !== "filament" && r.verdict !== "missing" && !String(r.value || "").includes(",") && r.key !== "printable_area" ? `<input data-aedit="${si}:${ri}" value="${esc(r.value ?? "")}" size="12">` : `<span class="mono">${esc(r.value ?? "-")}</span>`}</td>
        <td>${verdict(r)}</td><td class="muted">${esc(r.message || "")}</td></tr>`).join("")}</tbody></table>
        ${sec.rows[0].kind !== "filament" ? `<button class="ghost" data-asave="${si}">Save my changes as a new profile copy</button>` : '<span class="muted">Filament presets are changed on the Filaments page.</span>'}` : ""}</div>`).join("")}
    <div id="asl-editmsg" class="muted"></div></div>`;
  out.querySelectorAll("[data-asave]").forEach((b) => b.onclick = async () => {
    const si = Number(b.dataset.asave), sec = p.review.sections[si], changes = {};
    sec.rows.forEach((r, ri) => { const i = out.querySelector(`[data-aedit="${si}:${ri}"]`); if (i && i.value.trim() !== String(r.value ?? "")) changes[r.key] = i.value.trim(); });
    const em = document.getElementById("asl-editmsg");
    if (!Object.keys(changes).length) { em.innerHTML = '<span class="tag warn">nothing changed in that profile</span>'; return; }
    try {
      const np = await api(`/api/assisted/profiles/${sec.rows[0].profile_id}/override`, { method: "POST", body: { changes } });
      asl[sec.rows[0].kind === "machine" ? "machine" : "process"] = String(np.id); aslSavePrefs();
      asl.msg = `Saved "${np.name}" (a copy; the original is untouched) and selected it.`; asl.plan = null; asstRenderSlice();
    } catch (e) { em.innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; }
  });
}

async function aslStart() {
  const msg = document.getElementById("asl-msg"), btn = document.getElementById("asl-go");
  asl.msg = ""; msg.textContent = "";
  btn.disabled = true; btn.textContent = "Starting...";
  try { asl.job = await api(`/api/assisted/products/${asst.product.id}/slice`, { method: "POST", body: aslBody() }); }
  catch (e) {
    btn.disabled = false; btn.textContent = "Slice";
    const stale = /changed on disk|missing on disk|re-register/.test(e.message);
    msg.innerHTML = `<span class="tag bad">${esc(e.message)}</span>${stale ? ' <button id="asl-resync">Refresh my profiles from the slicer</button>' : ""}`;
    const rs = document.getElementById("asl-resync"); if (rs) rs.onclick = () => aslSyncPresets(false);
    return;
  }
  asl.running = true; btn.textContent = "Slicing..."; msg.textContent = "";
  clearInterval(asl.poll);
  const done = () => { asl.running = false; clearInterval(asl.poll); const b = document.getElementById("asl-go"); if (b) { b.disabled = false; b.textContent = "Slice"; } const m = document.getElementById("asl-msg"); if (m) m.textContent = ""; };
  asl.poll = setInterval(async () => {
    if (!document.getElementById("asl-job")) { asl.running = false; clearInterval(asl.poll); return; }
    let j; try { j = await api(`/api/slicing/jobs/${asl.job.id}`); } catch (e) { return; }
    document.getElementById("asl-job").innerHTML = `<p>Slice job #${j.id}: ${sliceStatusTag(j.status)} ${j.error ? esc(j.error) : ""}</p>`;
    if (!["queued", "running"].includes(j.status)) { done(); await aslLoadResults(); const r = document.getElementById("asl-results"); if (r) r.scrollIntoView({ block: "nearest", behavior: "smooth" }); }
  }, 1500);
}

async function aslLoadResults() {
  const box = document.getElementById("asl-results");
  if (!box) return;
  const { items } = await api(`/api/assisted/products/${asst.product.id}/slice-results`);
  asl.hasCurrent = items.some((j) => j.status === "completed" && j.current);
  if (typeof asstProgress === "function") asstProgress();
  if (!items.length) { box.innerHTML = '<h3>Results</h3><div class="muted">No assisted slice yet.</div>'; return; }
  box.innerHTML = `<h3>Results</h3>${items.map((j) => `<div class="panel" style="margin:8px 0">
    <p>Job #${j.id} ${sliceStatusTag(j.status)} ${j.status === "completed" ? (j.current ? '<span class="tag ok">current</span>' : `<span class="tag warn">${esc(j.stale_reason)}</span>`) : ""}
      ${j.print_time_seconds !== null && j.print_time_seconds !== undefined ? `&middot; ${esc(fmtDuration(j.print_time_seconds))}` : ""} ${j.filament_grams !== null && j.filament_grams !== undefined ? `&middot; ${aslG(j.filament_grams)}` : ""}
      ${j.error ? `<span class="tag bad">${esc(j.error)}</span>` : ""}</p>
    ${(j.notes || []).concat(j.warnings || [], (j.validation && j.validation.warnings) || []).map((w) => `<div class="muted">${esc(w)}</div>`).join("")}
    ${j.usage ? `<table><thead><tr><th>Slot</th><th>Colour slot</th><th>Filament</th><th>Weight</th></tr></thead><tbody>${j.usage.map((u) => `<tr><td>${esc(u.slot)}</td><td>${esc(u.colour_slot_name || "-")}</td>
      <td>${esc(u.filament_name || "none known")} ${u.filament_source ? `<span class="tag">${esc(u.filament_source)}</span>` : ""}</td><td>${aslG(u.weight_g)}</td></tr>`).join("")}</tbody></table>
      <div class="toolbar" style="margin-top:6px"><label>Units <input type="number" min="1" value="${asl.units}" id="asl-units-${j.statistics_id}" style="width:70px"></label>
      <label><input type="checkbox" id="asl-rec-${j.statistics_id}"> save these as cost records</label>
      <button data-acost="${j.statistics_id}">Cost every variant from this slice</button></div><div id="asl-cost-${j.statistics_id}"></div>` : ""}</div>`).join("")}`;
  box.querySelectorAll("[data-acost]").forEach((b) => b.onclick = () => aslCosts(Number(b.dataset.acost)));
}

async function aslCosts(sid) {
  const out = document.getElementById(`asl-cost-${sid}`);
  asl.units = Math.max(1, Number(document.getElementById(`asl-units-${sid}`).value) || 1);
  let r;
  try { r = await api(`/api/assisted/products/${asst.product.id}/variant-costs`, { method: "POST", body: { statistics_id: sid, units: asl.units, record: document.getElementById(`asl-rec-${sid}`).checked } }); }
  catch (e) { out.innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; return; }
  out.innerHTML = `<div class="muted">${esc(r.label)} ${r.recorded ? "(saved)" : "(not saved)"}</div>
    ${r.variants.map((v) => { const c = v.cost; return `<div style="margin:8px 0"><b>${esc(v.title || v.variant_id)}</b>
      ${c.is_complete ? '<span class="tag ok">complete</span>' : '<span class="tag warn">partial</span>'} ${v.unfilled.length ? `<span class="tag warn">unfilled: ${esc(v.unfilled.join(", "))}</span>` : ""}
      <table><thead><tr><th>Colour slot</th><th>Filament</th><th>Grams</th><th>Cost</th><th></th></tr></thead><tbody>${v.slots.map((s) => `<tr><td>${esc(s.colour_slot || s.slot)}</td><td>${esc(s.filament || "none known")}</td>
        <td>${s.weight_g === null || s.weight_g === undefined ? "-" : aslG(s.weight_g)}${s.sliced_weight_g !== null && s.weight_g && Math.abs(Number(s.weight_g) - s.sliced_weight_g) > 0.05 ? ` <span class="muted">(sliced ${aslG(s.sliced_weight_g)})</span>` : ""}</td>
        <td>${aslMoney(s.cost, c.currency)} ${s.price_basis === "default" ? '<span class="tag warn">default price</span>' : ""}</td><td>${s.flags.map((f) => `<span class="tag warn">${esc(f)}</span>`).join(" ")}</td></tr>`).join("")}</tbody></table>
      <div>Filament ${aslMoney(c.filament_cost, c.currency)} &middot; electricity ${aslMoney(c.electricity_cost, c.currency)} &middot; machine ${aslMoney(c.machine_cost, c.currency)} &middot; consumables ${aslMoney(c.consumables_cost, c.currency)}
        &middot; parts ${aslMoney(c.parts_cost, c.currency)} &middot; allowances ${aslMoney(c.waste_cost, c.currency)}</div>
      <div><b>Total ${aslMoney(c.total_cost, c.currency)}</b> for ${c.units} unit(s), <b>${aslMoney(c.unit_cost, c.currency)}</b> each</div>
      ${(c.notes || []).concat(c.missing || []).map((n) => `<div class="muted">${esc(n)}</div>`).join("")}</div>`; }).join("")}`;
}


// --- open in slicer, import, queue (D57, D58) --------------------------------------------------------------------------------------------------
async function aslOpen() {
  const out = document.getElementById("asl-open-out"), msg = document.getElementById("asl-msg");
  if (!out) return;
  msg.textContent = "Preparing the project and opening the slicer...";
  try {
    const r = await api(`/api/assisted/products/${asst.product.id}/open-in-slicer`, { method: "POST", body: { ...aslBody(), launch: true } });
    out.innerHTML = `<div class="panel"><b>${r.launched ? "Opened in the slicer." : "Prepared, but the slicer did not open."}</b> ${r.prepared ? '<span class="tag ok">presets embedded</span>' : '<span class="tag warn">plain plate: pick presets in the slicer</span>'}
      ${r.launch_error ? `<div><span class="tag bad">${esc(r.launch_error)}</span></div>` : ""}
      <div class="muted mono">${esc(r.project)}</div>
      ${(r.warnings || []).map((w) => `<div class="muted">${esc(w)}</div>`).join("")}
      <div class="muted">${esc(r.next)}</div></div>`;
  } catch (e) { out.innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; }
  msg.textContent = "";
}

async function aslImport() {
  const out = document.getElementById("asl-open-out"), path = document.getElementById("asl-import-path").value.trim();
  if (!path) { out.innerHTML = '<span class="tag bad">Paste the path of the sliced file first.</span>'; return; }
  try {
    const r = await api(`/api/assisted/products/${asst.product.id}/import-sliced`, { method: "POST", body: { ...aslBody(), path } });
    out.innerHTML = `<div class="panel"><span class="tag ok">Imported</span> ${r.totals && r.totals.filament_grams ? esc(Number(r.totals.filament_grams).toFixed(1)) + " g" : ""}
      ${(r.warnings || []).map((w) => `<div class="muted">${esc(w)}</div>`).join("")}</div>`;
    aslLoadResults();
  } catch (e) { out.innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; }
}

async function aslOrcaStatus() {
  const box = document.getElementById("asl-orca");
  if (!box) return;
  if (asl.slicer !== "orcaslicer") { box.innerHTML = ""; return; }
  let h; try { h = (await api("/api/health")).orca_master_preset; } catch (e) { return; }
  box.innerHTML = h && h.valid ? `Orca Master Filament Preset: <b>${esc(h.name || "")}</b> <span class="mono">${esc(h.path)}</span> <button class="ghost" id="asl-orca-find">Change</button>`
    : `<span class="tag warn">Orca Master Filament Preset not set</span> <button id="asl-orca-find">Find my Orca preset</button>`;
  const fb = document.getElementById("asl-orca-find"); if (fb) fb.onclick = aslOrcaFind;       // the panel may have been redrawn while we waited
}

async function aslOrcaFind() {
  const box = document.getElementById("asl-orca");
  try {
    const r = await api("/api/orca/master-preset/find", { method: "POST", body: {} });
    if (!r.candidates.length) { box.innerHTML = `<span class="tag warn">No Orca filament presets found in ${esc(r.searched.join(", "))}.</span> Set slicers.orca_master_filament_preset in config.yaml instead.`; return; }
    const use = async (path) => {
      const k = await api("/api/orca/master-preset/confirm", { method: "POST", body: { path } });
      if (k.ok) aslOrcaStatus(); else box.innerHTML = `<span class="tag bad">${esc(k.error)}</span>`;
    };
    if (r.suggested) { await use(r.suggested); return; }              // one called Master: no question to ask
    box.innerHTML = `Which one is your Orca Master Filament Preset? ${r.candidates.slice(0, 8).map((c, i) => `<button class="ghost" data-oc="${i}" title="${esc(c.path)}">${esc(c.name)}</button>`).join(" ")}`;
    box.querySelectorAll("[data-oc]").forEach((b) => b.onclick = () => use(r.candidates[Number(b.dataset.oc)].path));
  } catch (e) { box.innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; }
}

async function aslQueueAdd() {
  const msg = document.getElementById("asl-msg");
  try {
    const b = aslBody();
    const r = await api("/api/assisted/queue", { method: "POST", body: { items: [{ product_id: asst.product.id }], slicer: b.slicer, printer_id: b.printer_id,
      machine_profile_id: b.machine_profile_id, process_profile_id: b.process_profile_id, reference_variant_id: b.reference_variant_id } });
    msg.innerHTML = r.failed ? `<span class="tag bad">${esc(r.items[0].error)}</span>` : '<span class="tag ok">Added to the queue</span>';
  } catch (e) { msg.innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; }
  aslLoadQueue();
}

async function aslLoadQueue() {
  const box = document.getElementById("asl-queue-box");
  if (!box) { clearTimeout(asl.queueTimer); return; }
  let q; try { q = await api("/api/assisted/queue"); } catch (e) { return; }
  const live = q.items.filter((i) => i.status === "queued" || i.status === "running");
  box.innerHTML = !q.items.length ? "" : `<h3>Slice queue ${live.length ? `<span class="tag">${live.length} waiting or running</span>` : ""}</h3>
    ${live.length ? '<button class="ghost" id="asl-qcancel">Cancel everything waiting</button>' : ""}
    <table><thead><tr><th>Product</th><th>Slicer</th><th>Status</th><th>Filament</th><th></th></tr></thead><tbody>${q.items.slice(0, 15).map((i) => `<tr>
      <td>${esc(i.title || i.product_id)}</td><td>${esc(i.slicer)}</td><td>${sliceStatusTag(i.status)}${i.position ? ` <span class="muted">#${i.position}</span>` : ""}${i.error ? `<div class="muted">${esc(i.error)}</div>` : ""}</td>
      <td>${i.filament_grams ? esc(Number(i.filament_grams).toFixed(1)) + " g" : ""}</td>
      <td>${i.status === "queued" || i.status === "running" ? `<button class="ghost" data-qc="${i.job_id}">Cancel</button>` : ""}</td></tr>`).join("")}</tbody></table>`;
  box.querySelectorAll("[data-qc]").forEach((b) => b.onclick = async () => { await api("/api/assisted/queue/cancel", { method: "POST", body: { job_ids: [Number(b.dataset.qc)] } }); aslLoadQueue(); });
  const all = document.getElementById("asl-qcancel");
  if (all) all.onclick = async () => { await api("/api/assisted/queue/cancel", { method: "POST", body: { all_queued: true } }); aslLoadQueue(); };
  clearTimeout(asl.queueTimer);
  if (live.length) asl.queueTimer = setTimeout(aslLoadQueue, 3000);
}
