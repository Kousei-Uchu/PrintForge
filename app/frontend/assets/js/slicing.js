"use strict";

let slicePoll = null;
let slicePrefill = null; // {id, name} set by the asset drawer's "Slice..." button

function fmtDuration(sec) {
  if (sec === null || sec === undefined) return "-";
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60);
  return h ? `${h} h ${m} min` : `${m} min ${Math.round(sec % 60)} s`;
}

function sliceStatusTag(s) {
  const cls = s === "completed" ? "ok" : s === "failed" || s === "interrupted" ? "bad" : "warn";
  return `<span class="tag ${cls}">${esc(s)}</span>`;
}

/** Read the presets saved in each slicer's own folder and bring them into Forge (profiles as full files, a printer per machine profile).
    Returns { html, found, added, refreshed, printers } where html is a short report for the page. */
async function slicerSyncAll() {
  const names = { orcaslicer: "OrcaSlicer", bambu_studio: "Bambu Studio" };
  const tot = { found: 0, added: 0, refreshed: 0, printers: 0 }, skipped = [], searched = [];
  for (const sl of Object.keys(names)) {
    const f = await api(`/api/slicing/discover?slicer=${sl}`);
    searched.push(...f.searched);
    if (!f.items.length) continue;
    tot.found += f.items.length;
    const r = await api("/api/slicing/discover/import", { method: "POST", body: { slicer: sl } });
    tot.added += r.added.length; tot.refreshed += r.refreshed.length; tot.printers += r.printers_created.length;
    r.skipped.forEach((x) => skipped.push(`${names[sl]} ${x.kind} "${x.name}": ${x.reason}`));
  }
  apiForget();
  let html;
  if (!tot.found) html = `<span class="tag warn">No saved presets found.</span> <span class="muted">Looked in ${searched.map(esc).join(" and ")}. Save a printer and a process preset in your slicer once, then try again.</span>`;
  else html = `<span class="tag ok">Done</span> ${tot.added} new profile(s), ${tot.refreshed} refreshed, ${tot.printers} printer(s) made from your machine profiles.`
    + (skipped.length ? `<details><summary class="muted">${skipped.length} preset(s) could not be used</summary><ul>${skipped.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></details>` : "");
  return { html, ...tot };
}

async function renderSlicing(view) {
  view.innerHTML = `
    <div class="banner">Forge doesn't slice anything itself. It asks your own OrcaSlicer or Bambu Studio to slice a copy of the file, then reads the
      print time and filament back. Your original files are never changed. <b>Most people only need to press "Find my printers and profiles" once.</b></div>
    <div class="panel"><h2>Slicer programs</h2><div class="help">These are the programs Forge uses to slice. You need at least one.</div><div id="sl-slicers"></div></div>
    <div class="panel"><h2>Printers and profiles</h2>
      <div class="toolbar"><button class="primary" id="pf-sync">Find my printers and profiles</button>
        <span class="muted">Reads the presets saved in OrcaSlicer and Bambu Studio, makes a printer from each machine profile, and keeps full copies of the profiles. Nothing in the slicer's folders is changed.</span></div>
      <div id="pf-sync-out" class="muted"></div>
      <div id="sl-profiles"></div>
      <details style="margin-top:8px"><summary class="muted">Add a profile by file path instead</summary>
      <div class="toolbar" style="margin-top:8px">
        <select id="pf-slicer"><option value="orcaslicer">orcaslicer</option><option value="bambu_studio">bambu_studio</option></select>
        <select id="pf-kind"><option>machine</option><option>process</option><option>filament</option></select>
        <input id="pf-name" placeholder="Name" size="18">
        <input id="pf-path" placeholder="Full path to settings .json" size="42">
        <button id="pf-add">Register</button></div>
      <div id="pf-msg" class="muted"></div></details></div>
    <div class="panel"><h2>Slice a file directly</h2><div class="help">For a one-off slice of any file. To slice a product, use <a href="#assisted">Slice a product</a> instead.</div><div id="sl-new"></div></div>
    <div class="panel"><h2>Slice history</h2><div id="sl-jobs"></div></div>`;
  document.getElementById("pf-add").onclick = addProfile;
  document.getElementById("pf-sync").onclick = async (e) => {
    const out = document.getElementById("pf-sync-out"); e.target.disabled = true; out.textContent = "Reading your slicer presets...";
    try { out.innerHTML = (await slicerSyncAll()).html; await loadProfiles(); renderNewJob(); } catch (err) { out.innerHTML = `<span class="tag bad">${esc(err.message)}</span>`; }
    e.target.disabled = false;
  };
  await Promise.all([loadSlicers(), loadProfiles()]);
  renderNewJob();
  await loadJobs();
}

async function loadSlicers() {
  const { items } = await api("/api/slicing/slicers");
  const box = document.getElementById("sl-slicers");
  box.innerHTML = items.map((s) => {
    const p = s.probe;
    const flags = p && p.flags ? Object.entries(p.flags).map(([f, ok]) => `<span class="tag ${ok ? "ok" : "bad"}">${esc(f)}</span>`).join(" ") : "";
    return `<div class="cand"><b>${esc(s.key)}</b> ${s.found ? '<span class="tag ok">found</span>' : '<span class="tag bad">not found</span>'}
      ${s.enabled ? "" : '<span class="tag warn">disabled</span>'} <span class="mono muted">${esc(s.path || "Not installed here, or Forge can't find it. Set slicers." + s.key + ".executable in config.yaml")}</span>
      ${s.found ? `<button data-probe="${esc(s.key)}">Check installed version</button>` : ""}
      ${p ? `<div class="muted" style="margin-top:4px">${p.verified ? "Checked against the installed binary's --help" : "Not verified"}${p.banner && p.banner.length ? ": " + esc(p.banner[0]) : ""}
        ${p.error ? `<span class="tag bad">${esc(p.error)}</span>` : ""}<div>${flags}</div></div>` : ""}</div>`;
  }).join("");
  box.querySelectorAll("[data-probe]").forEach((b) => b.onclick = async () => {
    b.disabled = true; b.textContent = "Checking...";
    try { await api(`/api/slicing/slicers/${b.dataset.probe}/probe`, { method: "POST" }); } catch (e) { alert(e.message); }
    loadSlicers();
  });
}

let sliceProfiles = [];
async function loadProfiles() {
  sliceProfiles = (await api("/api/slicing/profiles", { ttl: 30000 })).items;
  const box = document.getElementById("sl-profiles");
  if (!sliceProfiles.length) { box.innerHTML = '<div class="muted">No profiles registered yet.</div>'; return; }
  box.innerHTML = `<table><thead><tr><th>Name</th><th>Slicer</th><th>Kind</th><th>File</th><th></th></tr></thead><tbody>
    ${sliceProfiles.map((p) => `<tr><td>${esc(p.name)}</td><td>${esc(p.slicer)}</td><td>${esc(p.kind)}</td>
      <td class="path">${esc(p.path)} ${p.file_exists ? "" : '<span class="tag bad">missing</span>'}</td>
      <td><button class="ghost" data-del="${p.id}" title="Removes the registration only">Remove</button></td></tr>`).join("")}</tbody></table>`;
  box.querySelectorAll("[data-del]").forEach((b) => b.onclick = async () => {
    await api(`/api/slicing/profiles/${b.dataset.del}`, { method: "DELETE" });
    await loadProfiles(); renderNewJob();
  });
}

async function addProfile() {
  const msg = document.getElementById("pf-msg");
  try {
    await api("/api/slicing/profiles", { method: "POST", body: {
      slicer: document.getElementById("pf-slicer").value, kind: document.getElementById("pf-kind").value,
      name: document.getElementById("pf-name").value, path: document.getElementById("pf-path").value.trim() } });
    msg.textContent = "Registered.";
    document.getElementById("pf-name").value = ""; document.getElementById("pf-path").value = "";
    await loadProfiles(); renderNewJob();
  } catch (e) { msg.innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; }
}

function renderNewJob() {
  const box = document.getElementById("sl-new");
  if (!box) return;
  box.innerHTML = `
    <div class="toolbar"><input id="nj-q" placeholder="Search a model file by name" size="30" value="${esc(slicePrefill ? slicePrefill.name : "")}">
      <select id="nj-asset" style="max-width:380px"></select>
      <select id="nj-slicer"><option>orcaslicer</option><option>bambu_studio</option></select>
      <label>Plate <input id="nj-plate" type="number" min="0" value="0" style="width:60px" title="0 = all plates"></label></div>
    <div class="toolbar"><label>Printer <select id="nj-printer"><option value="">(none)</option></select></label>
      <span id="nj-fils" class="toolbar"></span></div>
    <div id="nj-profiles" class="toolbar"></div>
    <div class="toolbar"><button class="primary" id="nj-go">Slice</button><span id="nj-msg" class="muted"></span></div>`;
  const drawProfiles = () => {
    const sl = document.getElementById("nj-slicer").value;
    const mine = sliceProfiles.filter((p) => p.slicer === sl);
    document.getElementById("nj-profiles").innerHTML = mine.length
      ? mine.map((p) => `<label><input type="checkbox" class="nj-prof" value="${p.id}"> ${esc(p.kind)}: ${esc(p.name)}</label>`).join("")
      : '<span class="muted">No profiles for this slicer. A project 3MF carries its own settings; an STL needs a machine and process profile.</span>';
  };
  const search = async () => {
    const q = document.getElementById("nj-q").value;
    const p = new URLSearchParams({ q, source_type: "file", page_size: 25 });
    const data = await api("/api/assets?" + p);
    const sel = document.getElementById("nj-asset");
    const items = data.items.filter((a) => ["stl", "obj", "3mf", "step", "stp"].includes(String(a.extension).replace(".", "").toLowerCase()));
    sel.innerHTML = items.map((a) => `<option value="${a.id}" ${slicePrefill && slicePrefill.id === a.id ? "selected" : ""}>${esc(a.filename)} - ${esc(a.virtual_path)}</option>`).join("") || "<option value=''>No matching files</option>";
  };
  let t; document.getElementById("nj-q").addEventListener("input", () => { clearTimeout(t); t = setTimeout(search, 250); });
  document.getElementById("nj-slicer").addEventListener("change", drawProfiles);
  document.getElementById("nj-go").onclick = async () => {
    const msg = document.getElementById("nj-msg");
    const asset = Number(document.getElementById("nj-asset").value);
    if (!asset) { msg.innerHTML = '<span class="tag bad">Choose a file first</span>'; return; }
    try {
      const j = await api("/api/slicing/jobs", { method: "POST", body: {
        asset_id: asset, slicer: document.getElementById("nj-slicer").value, plate: Number(document.getElementById("nj-plate").value) || 0,
        profile_ids: [...document.querySelectorAll(".nj-prof:checked")].map((c) => Number(c.value)),
        printer_id: Number(document.getElementById("nj-printer").value) || null,
        filament_ids: [...document.querySelectorAll(".nj-fil:checked")].map((c) => Number(c.value)) } });
      msg.textContent = `Job #${j.id} queued.`; slicePrefill = null; loadJobs();
    } catch (e) { msg.innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; }
  };
  drawProfiles(); search();
  Promise.all([api("/api/printers", { ttl: 30000 }), api("/api/filaments", { ttl: 30000 })]).then(([pr, fl]) => {
    document.getElementById("nj-printer").innerHTML += pr.items.map((p) => `<option value="${p.id}">${esc(p.name)}</option>`).join("");
    document.getElementById("nj-fils").innerHTML = fl.items.length ? '<span class="muted">Filaments in slot order:</span> ' +
      fl.items.map((f) => `<label><input type="checkbox" class="nj-fil" value="${f.id}"> ${esc(f.name)}</label>`).join("") : '<span class="muted">Add filaments on the Production page to get costs.</span>';
  }).catch(() => {});
}

async function loadJobs() {
  clearTimeout(slicePoll);
  const box = document.getElementById("sl-jobs");
  if (!box) return;
  const { items } = await api("/api/slicing/jobs?page_size=15");
  if (!items.length) { box.innerHTML = '<div class="muted">No slice jobs yet.</div>'; return; }
  box.innerHTML = `<table><thead><tr><th>#</th><th>File</th><th>Slicer</th><th>Status</th><th>Print time</th><th>Filament</th><th>Finished</th></tr></thead><tbody>
    ${items.map((j) => `<tr class="row" tabindex="0" data-id="${j.id}"><td>${j.id}</td><td>${esc(j.asset_name || j.asset_id)}</td><td>${esc(j.slicer)}</td>
      <td>${sliceStatusTag(j.status)}${j.error ? `<div class="muted">${esc(j.error)}</div>` : ""}</td>
      <td>${fmtDuration(j.print_time_seconds)}</td>
      <td>${j.filament_grams !== null ? esc(j.filament_grams) + " g" : "-"}${j.filament_meters !== null ? " · " + esc(j.filament_meters) + " m" : ""}</td>
      <td>${fmtDate(j.finished_at)}</td></tr>`).join("")}</tbody></table>`;
  box.querySelectorAll("tr.row").forEach((r) => r.onclick = () => openJob(r.dataset.id));
  if (items.some((j) => j.status === "queued" || j.status === "running")) slicePoll = setTimeout(loadJobs, 1500);
}

async function openJob(id) {
  const j = await api(`/api/slicing/jobs/${id}`);
  document.getElementById("drawer-title").textContent = `Slice job #${j.id}`;
  const kv = [["Status", j.status], ["Slicer", j.slicer], ["Plate", j.plate === 0 ? "all" : j.plate], ["Exit code", j.exit_code ?? "-"],
    ["Print time", fmtDuration(j.print_time_seconds)], ["Filament", j.filament_grams !== null ? `${j.filament_grams} g` : "-"],
    ["Output 3MF", j.output_3mf || "-"], ["Started", fmtDate(j.started_at)], ["Finished", fmtDate(j.finished_at)]];
  const warn = [...(j.notes || []), ...(j.warnings || [])];
  document.getElementById("drawer-body").innerHTML = `
    <dl class="kv">${kv.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("")}</dl>
    ${j.error ? `<div class="tag bad">${esc(j.error)}</div>` : ""}
    ${warn.map((w) => `<div class="tag warn" style="display:block;margin:4px 0">${esc(w)}</div>`).join("")}
    ${["queued", "running"].includes(j.status) ? `<button id="cancel-job">Cancel job</button>` : ""}
    ${j.status === "completed" ? `<h2>Plate contents</h2><div id="plate-box"><button id="plate-analyse">Analyse what is on this plate</button></div>` : ""}
    <h2>Command</h2><pre>${esc((j.command || []).join(" \n"))}</pre>
    <h2>Slicer output</h2><pre>${esc(j.log_tail || "(none)")}</pre>
    <h2>Reported statistics</h2><pre>${esc(JSON.stringify(j.result, null, 2))}</pre>`;
  const c = document.getElementById("cancel-job");
  if (c) c.onclick = async () => { await api(`/api/slicing/jobs/${id}/cancel`, { method: "POST" }); openJob(id); loadJobs(); };
  const pa = document.getElementById("plate-analyse");
  if (pa) pa.onclick = () => runPlateAnalysis(id);
  document.getElementById("drawer").hidden = false;
}


// ---- plate contents: what is on the plate, how many complete sets of which product (rule-based; a person confirms it)
async function runPlateAnalysis(jobId) {
  const box = document.getElementById("plate-box");
  box.innerHTML = '<span class="muted">Reading the project file...</span>';
  try {
    const r = await api("/api/plates/analyse", { method: "POST", body: JSON.stringify({ source_kind: "slice_job", source_id: Number(jobId) }) });
    renderPlate(box, r, jobId);
  } catch (e) { box.innerHTML = `<div class="tag bad">${esc(e.message || e)}</div>`; }
}

function renderPlate(box, r, jobId) {
  const a = r.analysis;
  const prodName = (pid) => (a.products.find((p) => p.product_id === pid) || {}).title || (pid ? `product ${pid}` : "-");
  const opts = (g) => {
    const ids = new Set([(g.assignment || {}).product_id, ...(((g.assignment || {}).alternatives) || []).map((x) => x.product_id)].filter(Boolean));
    return `<option value="">(keep)</option>${[...ids].map((id) => `<option value="${id}">${esc(prodName(id))} (#${id})</option>`).join("")}<option value="ignore">Not a product (ignore)</option>`;
  };
  box.innerHTML = `
    <div class="tag ${r.status === "confirmed" ? "ok" : a.needs_review ? "warn" : ""}">${esc(r.status)}${a.needs_review ? " - needs review" : ""}</div>
    ${a.multi_product ? '<div class="tag warn">Several products share this plate</div>' : ""}
    ${(a.review_reasons || []).map((x) => `<div class="muted">- ${esc(x)}</div>`).join("")}
    ${(a.warnings || []).map((x) => `<div class="muted">! ${esc(x)}</div>`).join("")}
    <table><thead><tr><th>Objects</th><th>Copies</th><th>Triangles</th><th>Assigned to</th><th>Basis</th><th>Change</th></tr></thead><tbody>
    ${a.groups.map((g) => `<tr data-key="${esc(g.key)}"><td>${esc(g.names.join(", "))}</td><td>${g.instances}</td><td>${g.triangles ?? "?"}</td>
      <td>${g.assignment ? esc(prodName(g.assignment.product_id)) : "<i>unmatched</i>"}</td>
      <td>${g.assignment ? esc(g.assignment.method) + (g.assignment.ambiguous ? " (ambiguous)" : "") : "-"}</td>
      <td><select class="pl-pick">${opts(g)}</select> <input class="pl-pid" size="5" placeholder="id"></td></tr>`).join("")}</tbody></table>
    <h2>Products</h2>
    ${a.products.length ? `<table><thead><tr><th>Product</th><th>Complete sets</th><th>Status</th><th>Spare / missing</th><th>Plate share</th><th>Sets (override)</th></tr></thead><tbody>
    ${a.products.map((p) => `<tr data-pid="${p.product_id}"><td>${esc(p.title || p.product_id)}</td><td>${p.sets ?? "unknown"}</td><td>${esc(p.status)}</td>
      <td>${(p.spare || []).map((x) => `${esc(x.name)} +${x.spare}`).join(", ")}${(p.missing || []).length ? " missing: " + p.missing.map(esc).join(", ") : ""}</td>
      <td>${p.share === null || p.share === undefined ? "unknown" : Math.round(p.share * 100) + "%"}</td>
      <td><input class="pl-sets" size="4" value="${p.sets_source === "user" ? p.sets : ""}"></td></tr>`).join("")}</tbody></table>` : '<div class="muted">No product recognised on this plate. Confirm product-file links first, or assign groups above.</div>'}
    <div class="muted">Read from the project file by rules; shares are by model volume (calculated), not measured. Nothing is final until you confirm.</div>
    <div class="toolbar" style="margin-top:8px"><button id="pl-confirm">Confirm</button> <button id="pl-cost">Calculate costs</button> <span id="pl-msg" class="muted"></span></div>`;
  const msg = (t, bad) => { const m = document.getElementById("pl-msg"); m.textContent = t; m.className = bad ? "tag bad" : "muted"; };
  document.getElementById("pl-confirm").onclick = async () => {
    const groups = {}, sets = {};
    box.querySelectorAll("tr[data-key]").forEach((tr) => {
      const pick = tr.querySelector(".pl-pick").value, typed = tr.querySelector(".pl-pid").value.trim();
      if (typed && /^\d+$/.test(typed)) groups[tr.dataset.key] = { product_id: Number(typed) };
      else if (pick === "ignore") groups[tr.dataset.key] = { product_id: null };
      else if (pick) groups[tr.dataset.key] = { product_id: Number(pick) };
    });
    box.querySelectorAll("tr[data-pid]").forEach((tr) => { const v = tr.querySelector(".pl-sets").value.trim(); if (/^\d+$/.test(v)) sets[tr.dataset.pid] = Number(v); });
    try { renderPlate(box, await api(`/api/plates/${r.id}/confirm`, { method: "POST", body: JSON.stringify({ groups, sets }) }), jobId); }
    catch (e) { msg(e.message || e, true); }
  };
  document.getElementById("pl-cost").onclick = async () => {
    try {
      const out = await api(`/api/plates/${r.id}/costs`, { method: "POST", body: JSON.stringify({}) });
      msg(out.items.map((i) => i.skipped ? `product ${i.product_id}: ${i.skipped}` : `product ${i.product_id}: ${i.units} unit(s), total ${i.total_cost ?? "incomplete"}`).join(" | "));
    } catch (e) { msg(e.message || e, true); }
  };
}
