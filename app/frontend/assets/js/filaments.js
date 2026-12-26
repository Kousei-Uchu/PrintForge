"use strict";
/* Filament library + spool ledger.
   - Filaments = catalog entries (material/colour/price) used for costing and colour matching.
   - Spool types = tare catalog (empty spool weight).
   - Spools = individual physical spools (barcode/ID, gross/tare/net weight, status). */

const FIL_ORIGIN_FIELDS = ["colour_hex", "density_g_cm3", "transmission_distance_mm", "reflectivity", "roughness", "finish"];
let filRef = null, filEditing = null, filPrinters = [], filPreviewTimer = null, filPreviewSeq = 0;
let spoolTypes = [], filamentsCache = [];

function drawMaterial(canvas, recipe) {
  const W = canvas.width, H = canvas.height, ctx = canvas.getContext("2d"), img = ctx.createImageData(W, H);
  const inp = recipe.inputs, base = recipe.display.srgb, rough = inp["Roughness"], refl = inp["Specular IOR Level"];
  const metal = inp["Metallic"], coat = inp["Coat Weight"], trans = inp["Transmission Weight"];
  const shin = Math.max(2, 2 / (rough * rough + 1e-3) - 2), shin2 = 200 * (1 - inp["Coat Roughness"]);
  const L = norm([-0.5, -0.6, 0.62]), V = [0, 0, 1], Hh = norm([L[0] + V[0], L[1] + V[1], L[2] + V[2]]);
  const R = W * 0.4, cx = W / 2, cy = H / 2;
  for (let y = 0; y < H; y++) for (let x = 0; x < W; x++) {
    const i = (y * W + x) * 4, chk = ((x >> 4) + (y >> 4)) & 1, bg = chk ? 70 : 96;
    let r = bg, g = bg, b = bg;
    const dx = (x - cx) / R, dy = (y - cy) / R, d2 = dx * dx + dy * dy;
    if (d2 <= 1) {
      const n = [dx, dy, Math.sqrt(1 - d2)];
      const diff = Math.max(0, dot(n, L)) * 0.85 + 0.15;
      const nh = Math.max(0, dot(n, Hh));
      const spec = Math.pow(nh, shin) * (0.15 + refl * 0.85) * (1 - rough * 0.5);
      const cspec = Math.pow(nh, shin2) * coat * 0.9;
      const rim = Math.pow(1 - n[2], 3) * 0.25;
      const alpha = 1 - trans * 0.8;
      const sc = [0, 1, 2].map((k) => metal ? base[k] / 255 : 1);
      const col = [r, g, b];
      for (let k = 0; k < 3; k++) {
        const lit = base[k] * diff * (1 - metal * 0.35) + 255 * (spec * sc[k] + cspec) + 255 * rim * trans;
        col[k] = Math.min(255, lit * alpha + [r, g, b][k] * (1 - alpha) * (0.55 + 0.45 * base[k] / 255));
      }
      [r, g, b] = col;
      const edge = Math.min(1, (1 - Math.sqrt(d2)) * R / 1.5);
      r = bg + (r - bg) * edge; g = bg + (g - bg) * edge; b = bg + (b - bg) * edge;
    }
    img.data[i] = r; img.data[i + 1] = g; img.data[i + 2] = b; img.data[i + 3] = 255;
  }
  ctx.putImageData(img, 0, 0);
}
function dot(a, b) { return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]; }
function norm(a) { const l = Math.hypot(...a); return a.map((v) => v / l); }
function swatch(hex) { return hex ? `<span style="display:inline-block;width:12px;height:12px;border-radius:50%;background:${esc(hex)};border:1px solid var(--line)"></span>` : ""; }
function fmtG(v) { return v == null || v === "" ? "-" : `${Number(v).toFixed(1)} g`; }

async function renderFilaments(view) {
  [filRef, filPrinters] = await Promise.all([api("/api/filaments/reference", { ttl: 30000 }), api("/api/printers", { ttl: 30000 }).then((r) => r.items)]);
  view.innerHTML = `
    <div class="banner">Filaments is a ledger. <b>Filament catalog</b> defines what you buy (material/colour/price). <b>Spool types</b> define empty-spool tare weights.
      <b>Spools</b> are individual physical spools (barcode/ID) with gross/tare/net weight tracking.</div>
    <div class="panel"><h2>Spool ledger (individual spools)</h2>
      <div class="toolbar">
        <input id="sp-q" placeholder="Search barcode / label / filament" size="28">
        <select id="sp-status"><option value="">Active statuses</option><option>sealed</option><option>open</option><option>empty</option><option>retired</option><option>lost</option></select>
        <label><input type="checkbox" id="sp-inactive"> show inactive</label>
        <button class="primary" id="sp-new">Add spool</button>
      </div>
      <div id="sp-list"></div>
      <div id="sp-editor"></div>
    </div>
    <div class="panel"><h2>Spool types (tare / empty spool weights)</h2>
      <div class="help">Used to subtract spool weight from a gross measurement to get net filament remaining.</div>
      <div class="toolbar"><button id="st-new">Add spool type</button><label><input type="checkbox" id="st-inactive"> show retired</label></div>
      <div id="st-list"></div>
      <div id="st-editor"></div>
    </div>
    <div class="panel"><h2>Filament catalog</h2><div class="toolbar"><label><input type="checkbox" id="fl-inactive"> show retired ones</label>
      <button class="primary" id="fl-new">New filament</button>
      <button class="ghost" id="fl-scan" title="Take or choose a photo of the printed side of a spool; Forge reads it and drafts a filament">Scan a spool photo</button>
      <input type="file" id="fl-scan-file" accept="image/*" capture="environment" multiple hidden></div><div id="fl-list"></div></div>
    <div id="fl-editor"></div>`;
  document.getElementById("fl-new").onclick = () => openFilamentEditor(null);
  document.getElementById("fl-scan").onclick = () => document.getElementById("fl-scan-file").click();
  document.getElementById("fl-scan-file").onchange = (e) => { const files = [...e.target.files]; e.target.value = ""; if (files.length) scanSpoolPhotos(files); };
  document.getElementById("fl-inactive").onchange = loadFilamentList;
  document.getElementById("st-new").onclick = () => openSpoolTypeEditor();
  document.getElementById("st-inactive").onchange = loadSpoolTypes;
  document.getElementById("sp-new").onclick = () => openSpoolEditor();
  document.getElementById("sp-q").oninput = debounce(loadSpools, 250);
  document.getElementById("sp-status").onchange = loadSpools;
  document.getElementById("sp-inactive").onchange = loadSpools;
  await Promise.all([loadSpoolTypes(), loadFilamentList(), loadSpools()]);
}

function debounce(fn, ms) { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; }

async function loadFilamentList() {
  const inactive = document.getElementById("fl-inactive").checked;
  const [{ items }, spools] = await Promise.all([
    api(`/api/filaments?include_inactive=${inactive}`),
    api(`/api/filament-spools?include_inactive=${inactive}`, { ttl: 5000 }).catch(() => ({items:[]}))
  ]);
  filamentsCache = items;
  const counts = {};
  for (const s of (spools.items || [])) {
    if (!s.is_active) continue;
    const c = counts[s.filament_id] || {count:0, net:0};
    c.count += 1; c.net += Number(s.net_weight_g || 0); counts[s.filament_id] = c;
  }
  document.getElementById("fl-list").innerHTML = items.length ? `<table><thead><tr><th></th><th>Name</th><th>Material</th><th>Finish</th>
    <th>Colour</th><th>Spools (ledger)</th><th>Remaining (ledger)</th><th>Price / g</th><th></th></tr></thead><tbody>${items.map((f) => {
      const c = counts[f.id] || {count:0, net:0};
      return `<tr>
    <td>${swatch(f.colour_hex)}</td><td>${esc(f.name)} ${f.is_placeholder ? '<span class="tag warn" title="Default values used when a colour slot is unfilled">placeholder</span>' : ""}
      ${f.is_active ? "" : '<span class="tag">retired</span>'}</td>
    <td>${esc([f.material_type, f.material_variant].filter(Boolean).join(" ") || "-")}</td><td>${esc(f.finish || "-")}</td><td>${esc(f.colour_name || "")}</td>
    <td>${c.count ? `${c.count} spool(s)` : '<span class="muted">0</span>'}</td><td>${c.count ? fmtG(c.net) : "-"}</td><td>${f.price_per_gram ? esc(f.price_per_gram) : "-"}</td>
    <td><button class="ghost" data-fedit="${f.id}">Edit</button> <button class="ghost" data-fspool="${f.id}">Add spool</button> ${f.is_active ? `<button class="ghost" data-fdel="${f.id}">Retire</button>` : ""}</td></tr>`; }).join("")}</tbody></table>`
    : '<div class="muted">No filaments yet. Add one: the editor shows a demo of its material as you type.</div>';
  document.querySelectorAll("[data-fedit]").forEach((b) => b.onclick = () => openFilamentEditor(Number(b.dataset.fedit)));
  document.querySelectorAll("[data-fspool]").forEach((b) => b.onclick = () => openSpoolEditor({ filament_id: Number(b.dataset.fspool) }));
  document.querySelectorAll("[data-fdel]").forEach((b) => b.onclick = async () => { await api(`/api/filaments/${b.dataset.fdel}`, { method: "DELETE" }); loadFilamentList(); });
}

const FIL_FIELDS = [  // [key, label, type, hint]
  ["name", "Name", "text", "Shown everywhere; e.g. Acme Silk PLA Sunset Orange"], ["manufacturer", "Manufacturer", "text"], ["brand", "Brand / line", "text"],
  ["material_type", "Material", "text", "PLA, PETG, ABS, TPU..."], ["material_variant", "Variant", "text", "Silk, Matte, CF..."],
  ["colour_name", "Colour friendly name", "text"], ["colour_hex", "Colour hex", "text", "#RRGGBB"], ["url", "Product URL", "text"],
  ["diameter_mm", "Diameter (mm)", "number"], ["density_g_cm3", "Density (g/cm3)", "number", "Used to rescale a slice when a variant uses a different material"],
  ["spool_weight_g", "Net spool weight (g)", "number", "Filament only, not spool + filament"], ["spool_price", "Spool price", "text"], ["currency", "Currency", "text"],
  ["spool_count", "Spools in stock (legacy)", "number", "Legacy catalog count; prefer Spool ledger below"], ["remaining_weight_g", "Remaining (g, legacy)", "number", "Legacy; prefer per-spool weights"],
  ["transmission_distance_mm", "Transmission distance (mm)", "number", "Thickness that lets about 10% of light through"],
  ["reflectivity", "Reflectivity (0-1)", "number"], ["roughness", "Roughness (0-1)", "number"],
];

function shrinkToJpeg(file, maxPx = 1600) {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file), img = new Image();
    img.onload = () => {
      const k = Math.min(1, maxPx / Math.max(img.width, img.height)), c = document.createElement("canvas");
      c.width = Math.max(1, Math.round(img.width * k)); c.height = Math.max(1, Math.round(img.height * k));
      c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
      URL.revokeObjectURL(url); resolve(c.toDataURL("image/jpeg", 0.85));
    };
    img.onerror = () => { URL.revokeObjectURL(url); reject(new Error(`${file.name} could not be opened as an image`)); };
    img.src = url;
  });
}

async function scanSpoolPhotos(files) {
  const ed = document.getElementById("fl-editor");
  ed.innerHTML = '<div class="panel"><div class="muted">Reading the label, then searching the web for the product. This can take a minute or two...</div></div>';
  try {
    const images = await Promise.all(files.slice(0, 3).map((f) => shrinkToJpeg(f)));
    const draft = await api("/api/filaments/scan-spool", { method: "POST", body: { images } });
    await openFilamentEditor(null, draft);
  } catch (e) { ed.innerHTML = `<div class="panel"><span class="tag bad">${esc(e.message)}</span></div>`; }
}

function draftPanel(d) {
  const LABEL = { photo: "read from the photo", web: "from a web page", typical: "typical value for the material, not read" };
  const rows = Object.entries(d.sources || {}).filter(([k]) => k in (d.fields || {})).map(([k, s]) => `<li><b>${esc(k)}</b>: ${esc(String(d.fields[k]))}
    <span class="tag">${esc(LABEL[s.from] || s.from)}</span>${s.url && /^https?:\/\//.test(s.url) ? ` <a href="${esc(s.url)}" target="_blank" rel="noopener noreferrer">page</a>` : "" }
    ${s.quote ? `<span class="muted">"${esc(s.quote)}"</span>` : ""}</li>`).join("");
  const web = d.web || {};
  return `<div class="banner" style="margin-bottom:10px"><b class="bt">Drafted from your spool photo.</b> Nothing is saved until you press Save. Check every value against the spool:
      a model reads the label and can be wrong.${d.legible === "partly" ? " <b>The label was only partly readable.</b>" : ""}
    <ul style="margin:6px 0">${rows || "<li>Nothing could be read.</li>"}</ul>
    ${(d.warnings || []).map((w) => `<div class="muted">${esc(w)}</div>`).join("")}
    <details><summary>What was read from the label</summary><pre style="white-space:pre-wrap">${esc(d.ocr_text || "(nothing)")}</pre>
      <div class="muted">Vision model: ${esc(d.vision_model || "")}. Web: ${web.searched ? `searched ${web.queries.length} time(s), read ${web.pages.length} page(s)` : "not used"}.</div></details></div>`;
}

async function openFilamentEditor(id, draft = null) {
  filEditing = id;
  let f = id ? await api(`/api/filaments/${id}`) : { currency: "AUD", diameter_mm: 1.75, property_origins: {}, slicer_presets: [] };
  if (draft && !id) f = { ...f, ...draft.fields, property_origins: { ...(draft.origins || {}) } };
  const draftBox = draft && !id ? draftPanel(draft) : "";
  const ed = document.getElementById("fl-editor");
  const origin = (k) => `<select data-o="${k}" title="Where this value came from"><option value="">origin?</option>${filRef.origins.map((o) =>
    `<option ${(f.property_origins || {})[k] === o ? "selected" : ""}>${o}</option>`).join("")}</select>`;
  ed.innerHTML = `<div class="panel"><h2>${id ? "Edit filament" : "New filament"}</h2>${draftBox}
    <div style="display:grid;grid-template-columns:minmax(300px,1fr) 280px;gap:18px">
      <div>${FIL_FIELDS.map(([k, label, type, hint]) => `<div class="set-row"><label title="${esc(hint || "")}">${esc(label)}</label>
        <span><input data-k="${k}" data-t="${type}" value="${esc(f[k] ?? "")}" ${hint ? `placeholder="${esc(hint)}"` : ""} style="width:62%">
        ${FIL_ORIGIN_FIELDS.includes(k) ? origin(k) : ""}${k === "density_g_cm3" ? ' <button class="ghost" id="fl-typical" type="button">Typical for material</button>' : ""}</span></div>`).join("")}
        <div class="set-row"><label>Finish</label><span><select data-k="finish" data-t="text"><option value="">(none)</option>${filRef.finishes.map((x) =>
          `<option ${f.finish === x ? "selected" : ""}>${x}</option>`).join("")}</select> ${origin("finish")}</span></div>
        <div class="set-row"><label title="Default values used when a colour slot is unfilled">Placeholder filament</label>
          <input type="checkbox" data-k="is_placeholder" data-t="bool" ${f.is_placeholder ? "checked" : ""}></div>
        <div class="set-row"><label>Notes</label><textarea data-k="notes" data-t="text" rows="2" style="width:90%">${esc(f.notes || "")}</textarea></div>
      </div>
      <div><canvas id="fl-canvas" width="240" height="240" style="border:1px solid var(--line);border-radius:8px"></canvas>
        <div id="fl-recipe" class="muted" style="font-size:12px;margin-top:6px"></div></div></div>
    <div class="toolbar"><button class="primary" id="fl-save">Save filament and material</button><button class="ghost" id="fl-close">Close</button>
      <span id="fl-msg" class="muted"></span></div>
    <details><summary>How to measure these values</summary>${filRef.measuring.map((m) => `<p><b>${esc(m.property)}</b>: ${esc(m.how)}
      <span class="tag">${esc(m.reliability)}</span></p>`).join("")}</details>
    <div id="fl-presets"></div></div>`;
  ed.querySelectorAll("[data-k],[data-o]").forEach((el) => { el.oninput = schedulePreview; el.onchange = schedulePreview; });
  document.getElementById("fl-save").onclick = saveFilament;
  document.getElementById("fl-close").onclick = () => { ed.innerHTML = ""; filEditing = null; };
  const typ = document.getElementById("fl-typical");
  typ.onclick = () => { const m = (ed.querySelector('[data-k="material_type"]').value || "").toUpperCase(), d = filRef.typical_density_g_cm3[m];
    if (d) { ed.querySelector('[data-k="density_g_cm3"]').value = d; ed.querySelector('[data-o="density_g_cm3"]').value = "estimated"; schedulePreview(); }
    else document.getElementById("fl-msg").textContent = "No typical density known for that material."; };
  updatePreview(); if (id) renderPresets(f);
  ed.scrollIntoView({ behavior: "smooth" });
}

function readFilamentForm() {
  const ed = document.getElementById("fl-editor"), body = {}, origins = {};
  ed.querySelectorAll("[data-k]").forEach((el) => {
    const k = el.dataset.k, t = el.dataset.t;
    if (t === "bool") body[k] = el.checked;
    else if (t === "number") body[k] = el.value.trim() === "" ? null : Number(el.value);
    else body[k] = el.value.trim() === "" ? null : el.value.trim();
  });
  if (body.spool_count !== null && body.spool_count !== undefined) body.spool_count = Math.round(body.spool_count);
  if (body.currency === null) delete body.currency;
  ed.querySelectorAll("[data-o]").forEach((el) => { if (el.value) origins[el.dataset.o] = el.value; });
  body.property_origins = origins;
  return body;
}

function schedulePreview() { clearTimeout(filPreviewTimer); filPreviewTimer = setTimeout(updatePreview, 150); }

async function updatePreview() {
  const b = readFilamentForm(), seq = ++filPreviewSeq, msg = document.getElementById("fl-recipe");
  const body = { name: b.name, colour_hex: /^#[0-9a-f]{6}([0-9a-f]{2})?$/i.test(b.colour_hex || "") ? b.colour_hex : null, finish: b.finish,
    roughness: b.roughness, reflectivity: b.reflectivity, transmission_distance_mm: b.transmission_distance_mm,
    density_g_cm3: b.density_g_cm3, property_origins: b.property_origins };
  try {
    const r = await api("/api/filaments/material-preview", { method: "POST", body });
    if (seq !== filPreviewSeq) return;
    drawMaterial(document.getElementById("fl-canvas"), r);
    const i = r.inputs;
    msg.innerHTML = `Preview of the generated material (${esc(r.finish)}): roughness ${i["Roughness"]}, specular ${i["Specular IOR Level"]},
      transmission ${i["Transmission Weight"]}, coat ${i["Coat Weight"]}.<br>` +
      Object.entries(r.sources).map(([k, v]) => `<span class="tag ${v === "preset" ? "warn" : ""}" title="${esc(k)}">${esc(k.replace("_", " "))}: ${esc(v)}</span>`).join(" ") +
      `<br>${r.notes.map(esc).join("<br>")}`;
  } catch (e) { msg.textContent = e.message; }
}

async function saveFilament() {
  const msg = document.getElementById("fl-msg"), body = readFilamentForm();
  if (!body.name) { msg.innerHTML = '<span class="tag bad">Name is required</span>'; return; }
  try {
    const saved = filEditing ? await api(`/api/filaments/${filEditing}`, { method: "PUT", body }) : await api("/api/filaments", { method: "POST", body });
    await loadFilamentList();
    if (!filEditing) await openFilamentEditor(saved.id);
    document.getElementById("fl-msg").innerHTML = '<span class="tag ok">Saved with its material</span>';
  } catch (e) { msg.innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; }
}

function renderPresets(f) {
  const box = document.getElementById("fl-presets"), pn = (id) => (filPrinters.find((p) => p.id === id) || {}).name || "any printer";
  box.innerHTML = `<h2 style="margin-top:14px">Slicer presets (per printer)</h2>
    <div class="muted">The slicer's own filament preset for this filament: its name, and the preset JSON if you want Forge to keep it. One per printer and slicer.</div>
    ${f.slicer_presets.length ? `<table><thead><tr><th>Printer</th><th>Slicer</th><th>Preset</th><th>JSON</th><th></th></tr></thead><tbody>${f.slicer_presets.map((p) =>
      `<tr><td>${esc(pn(p.printer_id))}</td><td>${esc(p.slicer)}</td><td>${esc(p.profile_name)}</td><td>${p.has_json ? "stored" : "-"}</td>
      <td><button class="ghost" data-pdel="${p.id}">Remove</button></td></tr>`).join("")}</tbody></table>` : '<div class="muted">None yet.</div>'}
    <div class="toolbar" style="margin-top:8px"><select id="fp-printer"><option value="">Any printer</option>${filPrinters.map((p) => `<option value="${p.id}">${esc(p.name)}</option>`).join("")}</select>
      <select id="fp-slicer"><option value="bambu_studio">Bambu Studio</option><option value="orcaslicer">OrcaSlicer</option></select>
      <input id="fp-name" placeholder="Preset name, e.g. Bambu PLA Basic @BBL X1C" size="38"><button id="fp-add">Save preset</button></div>
    <textarea id="fp-json" rows="3" style="width:100%" placeholder="Optional: paste the preset's JSON"></textarea><div id="fp-msg" class="muted"></div>`;
  box.querySelectorAll("[data-pdel]").forEach((b) => b.onclick = async () => {
    await api(`/api/filaments/${f.id}/slicer-presets/${b.dataset.pdel}`, { method: "DELETE" }); openFilamentEditor(f.id); });
  document.getElementById("fp-add").onclick = async () => {
    const m = document.getElementById("fp-msg"); let json = null;
    try { const t = document.getElementById("fp-json").value.trim(); json = t ? JSON.parse(t) : null; } catch { m.innerHTML = '<span class="tag bad">That JSON does not parse</span>'; return; }
    try {
      await api(`/api/filaments/${f.id}/slicer-presets`, { method: "PUT", body: { printer_id: document.getElementById("fp-printer").value ? Number(document.getElementById("fp-printer").value) : null,
        slicer: document.getElementById("fp-slicer").value, profile_name: document.getElementById("fp-name").value, profile_json: json } });
      openFilamentEditor(f.id);
    } catch (e) { m.innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; }
  };
}

/* ---------------- Spool types (tare catalog) ---------------- */
async function loadSpoolTypes() {
  const inactive = document.getElementById("st-inactive").checked;
  const { items } = await api(`/api/spool-types?include_inactive=${inactive}`);
  spoolTypes = items;
  const box = document.getElementById("st-list");
  box.innerHTML = items.length ? `<table><thead><tr><th>Name</th><th>Manufacturer</th><th>Material</th><th>Empty weight</th><th>Notes</th><th></th></tr></thead><tbody>
    ${items.map(t => `<tr><td>${esc(t.name)} ${t.is_active ? '' : '<span class="tag">retired</span>'}</td><td>${esc(t.manufacturer||'-')}</td><td>${esc(t.material||'-')}</td>
      <td>${fmtG(t.empty_weight_g)}</td><td class="muted">${esc(t.notes||'')}</td>
      <td><button class="ghost" data-stedit="${t.id}">Edit</button> ${t.is_active ? `<button class="ghost" data-stret="${t.id}">Retire</button>` : ''}</td></tr>`).join('')}</tbody></table>`
    : '<div class="muted">No spool types yet. Add the empty spool weights you use (e.g. Bambu plastic spool 250g) so gross weigh-ins can calculate net filament.</div>';
  box.querySelectorAll('[data-stedit]').forEach(b => b.onclick = () => openSpoolTypeEditor(items.find(x=>String(x.id)===String(b.dataset.stedit))));
  box.querySelectorAll('[data-stret]').forEach(b => b.onclick = async () => { await api(`/api/spool-types/${b.dataset.stret}`, {method:'DELETE'}); await loadSpoolTypes(); await loadSpools(); });
}

function openSpoolTypeEditor(t = null) {
  const ed = document.getElementById('st-editor');
  const v = t || {name:'', manufacturer:'', material:'plastic', empty_weight_g:'', notes:''};
  ed.innerHTML = `<div class="panel" style="margin-top:8px"><h3>${t ? 'Edit spool type' : 'New spool type'}</h3>
    <div class="form-grid">
      <label>Name<input id="st-name" value="${esc(v.name||'')}" placeholder="e.g. Bambu Lab plastic spool"></label>
      <label>Manufacturer<input id="st-mfr" value="${esc(v.manufacturer||'')}"></label>
      <label>Material<input id="st-mat" value="${esc(v.material||'')}" placeholder="plastic / cardboard / metal"></label>
      <label>Empty weight (g)<input id="st-w" type="number" step="0.1" value="${esc(v.empty_weight_g ?? '')}"></label>
    </div>
    <label>Notes<textarea id="st-notes" rows="2" style="width:100%">${esc(v.notes||'')}</textarea></label>
    <div class="toolbar"><button class="primary" id="st-save">Save</button><button class="ghost" id="st-cancel">Cancel</button> <span id="st-msg" class="muted"></span></div></div>`;
  document.getElementById('st-cancel').onclick = () => { ed.innerHTML=''; };
  document.getElementById('st-save').onclick = async () => {
    const msg = document.getElementById('st-msg');
    const body = { name: document.getElementById('st-name').value.trim(), manufacturer: document.getElementById('st-mfr').value.trim()||null,
      material: document.getElementById('st-mat').value.trim()||null, empty_weight_g: Number(document.getElementById('st-w').value),
      notes: document.getElementById('st-notes').value.trim()||null, is_active: t ? t.is_active : true };
    if (!body.name || !Number.isFinite(body.empty_weight_g) || body.empty_weight_g <= 0) { msg.innerHTML='<span class="tag bad">Name and empty weight are required</span>'; return; }
    try {
      if (t) await api(`/api/spool-types/${t.id}`, {method:'PUT', body}); else await api('/api/spool-types', {method:'POST', body});
      ed.innerHTML=''; await loadSpoolTypes(); await loadSpools();
    } catch (e) { msg.innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; }
  };
}

/* ---------------- Spool ledger (individual spools) ---------------- */
async function loadSpools() {
  const q = document.getElementById('sp-q').value.trim();
  const status = document.getElementById('sp-status').value;
  const inactive = document.getElementById('sp-inactive').checked;
  const params = new URLSearchParams();
  if (q) params.set('q', q);
  if (status) params.set('status', status);
  if (inactive) params.set('include_inactive', 'true');
  const { items } = await api(`/api/filament-spools?${params.toString()}`);
  const box = document.getElementById('sp-list');
  box.innerHTML = items.length ? `<table><thead><tr><th>ID</th><th>Barcode / Label</th><th>Filament</th><th>Spool type</th><th>Gross</th><th>Tare</th><th>Net remaining</th><th>Status</th><th></th></tr></thead><tbody>
    ${items.map(s => `<tr>
      <td class="mono">#${s.id}</td>
      <td>${esc(s.barcode || '')}${s.barcode && s.label ? '<br>' : ''}<span class="muted">${esc(s.label||'')}</span></td>
      <td>${swatch(s.filament_colour_hex)} ${esc(s.filament_name || ('#'+s.filament_id))}</td>
      <td>${esc(s.spool_type_name || '-')}</td>
      <td>${fmtG(s.gross_weight_g)}</td><td>${fmtG(s.tare_weight_g)}</td>
      <td><b>${fmtG(s.net_weight_g)}</b>${s.initial_net_weight_g ? `<div class="muted">of ${fmtG(s.initial_net_weight_g)}</div>` : ''}</td>
      <td><span class="tag ${s.status==='empty'?'warn':s.status==='open'?'ok':''}">${esc(s.status)}</span>${!s.is_active? ' <span class="tag">inactive</span>':''}</td>
      <td><button class="ghost" data-sweigh="${s.id}">Weigh</button> <button class="ghost" data-sedit="${s.id}">Edit</button></td>
    </tr>`).join('')}</tbody></table>` : '<div class="muted">No spools yet. Add an individual spool to track its barcode and remaining weight.</div>';
  box.querySelectorAll('[data-sedit]').forEach(b => b.onclick = () => openSpoolEditor(null, Number(b.dataset.sedit)));
  box.querySelectorAll('[data-sweigh]').forEach(b => b.onclick = () => quickWeighSpool(Number(b.dataset.sweigh), items.find(x=>x.id===Number(b.dataset.sweigh))));
}

async function quickWeighSpool(id, s) {
  const gross = prompt(`Gross weight (g) for spool #${id} (${s ? s.filament_name : ''}). Leave blank to enter net directly.`, s && s.gross_weight_g != null ? s.gross_weight_g : '');
  if (gross === null) return;
  let body = {};
  if (gross.trim() !== '') {
    body.gross_weight_g = Number(gross);
  } else {
    const net = prompt('Net filament weight remaining (g):', s && s.net_weight_g != null ? s.net_weight_g : '');
    if (net === null || net.trim() === '') return;
    body.net_weight_g = Number(net);
  }
  try { await api(`/api/filament-spools/${id}/weigh`, {method:'POST', body}); await loadSpools(); await loadFilamentList(); }
  catch (e) { alert(e.message); }
}

async function openSpoolEditor(prefill = null, id = null) {
  const ed = document.getElementById('sp-editor');
  if (!filamentsCache.length) { const r = await api('/api/filaments?include_inactive=false'); filamentsCache = r.items || []; }
  if (!spoolTypes.length) { const r = await api('/api/spool-types?include_inactive=false'); spoolTypes = r.items || []; }
  let s = { filament_id: filamentsCache[0]?.id || '', spool_type_id: '', barcode:'', label:'', gross_weight_g:'', tare_weight_g:'', net_weight_g:'', initial_net_weight_g:'', status:'sealed', location:'', notes:'', ...(prefill || {}) };
  if (id) s = await api(`/api/filament-spools/${id}`);
  ed.innerHTML = `<div class="panel" style="margin-top:8px"><h3>${id ? 'Edit spool #'+id : 'New spool'}</h3>
    <div class="form-grid">
      <label>Filament (catalog)<select id="sp-fil">${filamentsCache.map(f => `<option value="${f.id}" ${String(s.filament_id)===String(f.id)?'selected':''}>${esc(f.name)}</option>`).join('')}</select></label>
      <label>Spool type (tare)<select id="sp-type"><option value="">(none / manual tare)</option>${spoolTypes.map(t => `<option value="${t.id}" ${String(s.spool_type_id)===String(t.id)?'selected':''}>${esc(t.name)} (${t.empty_weight_g}g)</option>`).join('')}</select></label>
      <label>Barcode<input id="sp-bar" value="${esc(s.barcode||'')}" placeholder="scan or type barcode"></label>
      <label>Label / ID<input id="sp-label" value="${esc(s.label||'')}" placeholder="human label"></label>
      <label>Gross weight (g)<input id="sp-gross" type="number" step="0.1" value="${esc(s.gross_weight_g ?? '')}" placeholder="spool + filament"></label>
      <label>Tare override (g)<input id="sp-tare" type="number" step="0.1" value="${esc(s.tare_weight_g ?? '')}" placeholder="blank = use spool type"></label>
      <label>Net remaining (g)<input id="sp-net" type="number" step="0.1" value="${esc(s.net_weight_g ?? '')}" placeholder="auto from gross-tare"></label>
      <label>Initial net (g)<input id="sp-init" type="number" step="0.1" value="${esc(s.initial_net_weight_g ?? '')}"></label>
      <label>Status<select id="sp-st">${['sealed','open','empty','retired','lost'].map(x=>`<option ${s.status===x?'selected':''}>${x}</option>`).join('')}</select></label>
      <label>Location<input id="sp-loc" value="${esc(s.location||'')}" placeholder="shelf/bin"></label>
    </div>
    <label>Notes<textarea id="sp-notes" rows="2" style="width:100%">${esc(s.notes||'')}</textarea></label>
    <div class="help">Tip: enter gross weight and select a spool type; net is calculated as gross âˆ’ tare.</div>
    <div class="toolbar"><button class="primary" id="sp-save">Save spool</button><button class="ghost" id="sp-cancel">Cancel</button> <span id="sp-msg" class="muted"></span></div></div>`;
  document.getElementById('sp-cancel').onclick = () => { ed.innerHTML=''; };
  document.getElementById('sp-save').onclick = async () => {
    const msg = document.getElementById('sp-msg');
    const num = (idv) => { const v = document.getElementById(idv).value.trim(); return v === '' ? null : Number(v); };
    const body = {
      filament_id: Number(document.getElementById('sp-fil').value),
      spool_type_id: document.getElementById('sp-type').value ? Number(document.getElementById('sp-type').value) : null,
      barcode: document.getElementById('sp-bar').value.trim() || null,
      label: document.getElementById('sp-label').value.trim() || null,
      gross_weight_g: num('sp-gross'), tare_weight_g: num('sp-tare'), net_weight_g: num('sp-net'), initial_net_weight_g: num('sp-init'),
      status: document.getElementById('sp-st').value, location: document.getElementById('sp-loc').value.trim() || null,
      notes: document.getElementById('sp-notes').value.trim() || null, is_active: true,
    };
    try {
      if (id) await api(`/api/filament-spools/${id}`, {method:'PUT', body}); else await api('/api/filament-spools', {method:'POST', body});
      ed.innerHTML=''; await loadSpools(); await loadFilamentList();
    } catch (e) { msg.innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; }
  };
}

