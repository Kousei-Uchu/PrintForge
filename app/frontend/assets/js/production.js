"use strict";

const COST_PARTS = [["filament", "Filament"], ["electricity", "Electricity (estimated)"], ["machine", "Machine"],
  ["labour", "Labour"], ["consumables", "Consumables"], ["packaging", "Packaging"], ["parts", "Additional parts"], ["waste", "Waste / failed-print allowance"]];

function money(v, cur) { return v === null || v === undefined ? "-" : `${esc(Number(v).toFixed(2))} ${esc(cur || "")}`; }
function srcTag(s) { return `<span class="tag ${s === "unknown" ? "warn" : ""}" title="Where this number came from">${esc(s || "unknown")}</span>`; }

async function renderProduction(view) {
  view.innerHTML = `
    <div class="banner">Every figure here is an <b>estimate</b>. Print time and filament come from the slicer, and costs are worked out from the prices you entered.
      A dash (-) means "not entered yet", never zero.</div>
    <div class="panel"><h2>Slice results and costs</h2>
      <div class="toolbar"><span class="muted" id="pr-sum">Loading...</span><span class="spacer"></span>
        <a class="btn" href="/api/production/export?format=csv">Download as spreadsheet (CSV)</a></div>
      <div id="pr-results"></div></div>
    <div class="panel"><h2>Your printers</h2><div class="help">The cost of a print includes a share of each printer's price and its electricity. Fill in power, price and lifetime for better numbers.
      Printers found by "Find my printers and profiles" appear here too.</div>
      <div class="toolbar" style="margin-bottom:8px">
        <button id="pr-detect">Detect printers on network</button>
        <button id="pr-bambu-cloud">Connect Bambu Cloud</button>
        <span class="muted">Detect scans LAN for Moonraker. Bambu Cloud login lists your bound printers.</span>
      </div>
      <div id="pr-detect-out" class="muted"></div>
      <div id="pr-printers"></div>
      <details class="more"><summary>Add a printer by hand</summary>
        <div class="form-grid">
          <label>Name<input id="pn-name" placeholder="e.g. Bambu X1 Carbon"></label>
          <label>Maker<input id="pn-mfr" placeholder="e.g. Bambu Lab"></label>
          <label>Nozzle size (mm)<input id="pn-nozzle" placeholder="0.4"></label>
          <label>Average power (watts)<input id="pn-power" placeholder="e.g. 105"></label>
          <label>Purchase price<input id="pn-price" placeholder="e.g. 1800"></label>
          <label>Expected lifetime (hours)<input id="pn-life" placeholder="e.g. 5000"></label>
          <label>Upkeep cost per hour<input id="pn-maint" placeholder="e.g. 0.10"></label>
        </div>
        <div class="toolbar"><button class="primary" id="pn-add">Add printer</button></div></details>
      <div id="pn-msg" class="muted"></div></div>
    <div id="pr-analytics" hidden></div>`;
  document.getElementById("pn-add").onclick = addPrinter;
  document.getElementById("pr-detect").onclick = detectPrinters;
  document.getElementById("pr-bambu-cloud").onclick = connectBambuCloud;
  await Promise.all([loadAnalytics(), loadResults(), loadPrinters()]);
}

async function loadAnalytics() {
  const a = await api("/api/production/analytics");
  const sum = document.getElementById("pr-sum");
  if (sum) sum.textContent = a.statistics_records ? `${a.statistics_records} slice(s) on ${a.products_with_statistics} product(s). Average ${fmtDuration(a.average_estimated_time_seconds)}, ${a.total_estimated_filament_g} g of filament in total.` : "";
  return;
  const box = document.getElementById("pr-analytics");
  if (!a.statistics_records) { box.textContent = "No slice results yet."; return; }
  const mats = Object.entries(a.material_consumption_g).map(([k, v]) => `<span class="tag">${esc(k)}: ${esc(v)} g</span>`).join(" ");
  box.innerHTML = `<div class="cards">
      <div class="card"><div class="n">${a.statistics_records}</div><div class="l">Slice results</div></div>
      <div class="card"><div class="n">${a.products_with_statistics}</div><div class="l">Products with results</div></div>
      <div class="card"><div class="n">${fmtDuration(a.average_estimated_time_seconds)}</div><div class="l">Avg estimated print time</div></div>
      <div class="card"><div class="n">${esc(a.total_estimated_filament_g)} g</div><div class="l">Total estimated filament</div></div>
      <div class="card"><div class="n">${a.products_with_model_but_no_print_data}</div><div class="l">Products with a model but no print data</div></div></div>
    <div>${mats}</div>
    ${a.most_expensive_products.length ? `<h2 style="margin-top:10px">Most expensive to make (per unit)</h2>` +
      a.most_expensive_products.map((p) => `<div>${esc(p.title)} - ${money(p.unit_cost, p.currency)} ${p.complete ? "" : '<span class="tag warn">partial</span>'}</div>`).join("") : ""}`;
}

async function loadResults() {
  const { items } = await api("/api/production?page_size=25");
  const box = document.getElementById("pr-results");
  if (!items.length) { box.innerHTML = '<div class="muted">No slices yet. Open <a href="#assisted">Slice a product</a> to make your first one.</div>'; return; }
  box.innerHTML = `<table><thead><tr><th>#</th><th>Product</th><th>File</th><th>Est. time</th><th>Filament</th><th>Cost / unit</th><th>Checked</th></tr></thead><tbody>
    ${items.map((r) => { const c = r.latest_cost; return `<tr class="row" tabindex="0" data-id="${r.id}"><td>${r.id}</td>
      <td>${esc(r.product_title || "-")}</td><td>${esc(r.asset_name || "-")}</td><td>${fmtDuration(r.estimated_time_seconds)}</td>
      <td>${r.total_filament_weight_g !== null ? esc(r.total_filament_weight_g) + " g" : "-"}</td>
      <td>${c ? money(c.unit_cost, c.currency) + (c.is_complete ? "" : ' <span class="tag warn">partial</span>') : '<span class="muted">not calculated</span>'}</td>
      <td>${r.validation && r.validation.statistics_verified ? '<span class="tag ok">verified</span>' : '<span class="tag warn">unverified</span>'}</td></tr>`; }).join("")}</tbody></table>`;
  box.querySelectorAll("tr.row").forEach((r) => r.onclick = () => openResult(r.dataset.id));
}

async function openResult(id) {
  const r = await api(`/api/production/${id}`);
  const c = r.latest_cost;
  const prov = r.provenance || {};
  const fields = [["Estimated print time", fmtDuration(r.estimated_time_seconds), prov.estimated_time_seconds],
    ["Filament weight", r.total_filament_weight_g !== null ? r.total_filament_weight_g + " g" : "-", prov.total_filament_weight_g],
    ["Filament length", r.total_filament_length_mm !== null ? (r.total_filament_length_mm / 1000).toFixed(2) + " m" : "-", prov.total_filament_length_mm],
    ["Filament volume", r.total_filament_volume_cm3 !== null ? r.total_filament_volume_cm3 + " cm3" : "-", prov.total_filament_volume_cm3],
    ["Layers", r.layer_count ?? "-", prov.layer_count], ["Plates", r.plate_count ?? "-", prov.plate_count],
    ["Actual print duration", "-", prov.actual_print_duration]];
  const warn = (r.validation && r.validation.warnings) || [];
  document.getElementById("drawer-title").textContent = `Slice result #${r.id}`;
  document.getElementById("drawer-body").innerHTML = `
    <table><thead><tr><th>Measurement</th><th>Value</th><th>Source</th></tr></thead><tbody>
      ${fields.map(([k, v, s]) => `<tr><td>${esc(k)}</td><td>${esc(v)}</td><td>${srcTag(s)}</td></tr>`).join("")}</tbody></table>
    ${(r.filament_usage || []).length ? `<h2 style="margin-top:12px">Filament by slot</h2>` + r.filament_usage.map((u) =>
      `<div>Slot ${esc(u.slot)}: ${esc(u.filament_name || "not linked to your inventory")} - ${esc(u.material || "?")} ${u.weight_g !== null ? esc(u.weight_g) + " g" : ""}</div>`).join("") : ""}
    ${warn.map((w) => `<div class="tag warn" style="display:block;margin:4px 0">${esc(w)}</div>`).join("")}
    <h2 style="margin-top:12px">Cost</h2>
    ${c ? `<table><tbody>${COST_PARTS.map(([k, label]) => `<tr><td>${esc(label)}</td><td>${money(c[k + "_cost"], c.currency)}</td></tr>`).join("")}
        <tr><td><b>Total${c.is_complete ? "" : " (PARTIAL)"}</b></td><td><b>${money(c.total_cost, c.currency)}</b></td></tr>
        <tr><td>Per unit (${c.units} unit${c.units > 1 ? "s" : ""})</td><td>${money(c.unit_cost, c.currency)}</td></tr></tbody></table>
      ${(c.missing || []).map((m) => `<div class="tag bad" style="display:block;margin:4px 0">Missing: ${esc(m)}</div>`).join("")}
      ${(c.notes || []).map((m) => `<div class="tag warn" style="display:block;margin:4px 0">${esc(m)}</div>`).join("")}
      ${(c.not_configured || []).length ? `<div class="muted">Not included (not configured): ${esc(c.not_configured.join(", "))}</div>` : ""}
      <div class="muted">Calculated ${fmtDate(c.created_at)} - version ${c.calculation_version}. ${(r.cost_history || []).length} calculation(s) kept.</div>` : '<div class="muted">Not calculated yet.</div>'}
    <div class="toolbar" style="margin-top:10px"><label>Units in this print <input id="cc-units" type="number" min="1" value="${c ? c.units : 1}" style="width:60px"></label>
      <button class="primary" id="cc-go">${c ? "Recalculate" : "Calculate cost"}</button>
      ${r.product_id ? '<button id="cc-rec">Set as recommended for the product</button>' : ""}</div><div id="cc-msg"></div>
    <h2>Configuration</h2><pre>${esc(JSON.stringify(r.configuration, null, 2))}</pre>`;
  document.getElementById("cc-go").onclick = async () => {
    try { await api("/api/production/calculate", { method: "POST", body: { statistics_id: r.id, units: Number(document.getElementById("cc-units").value) || 1 } });
      await openResult(id); loadResults(); loadAnalytics(); } catch (e) { document.getElementById("cc-msg").innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; }
  };
  const rec = document.getElementById("cc-rec");
  if (rec) rec.onclick = async () => {
    try { await api(`/api/production/products/${r.product_id}/recommendation`, { method: "PUT", body: { statistics_id: r.id } });
      document.getElementById("cc-msg").innerHTML = '<span class="tag ok">Saved as the product\'s recommended configuration</span>'; }
    catch (e) { document.getElementById("cc-msg").innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; }
  };
  document.getElementById("drawer").hidden = false;
}

const numOrNull = (id) => { const v = document.getElementById(id).value.trim(); return v === "" ? null : v; };

async function loadPrinters() {
  const { items } = await api("/api/printers?include_inactive=false");
  document.getElementById("pr-printers").innerHTML = items.length ? `<table><thead><tr><th>Name</th><th>Maker</th><th>Nozzle</th><th>Power</th><th>Price</th><th>Lifetime</th><th>Tracked print time</th><th>Connection</th><th></th></tr></thead><tbody>
    ${items.map((p) => {
      const hrs = p.total_print_seconds != null ? (p.total_print_seconds/3600).toFixed(1) + ' h' : '-';
      const conn = p.connection_type ? `${esc(p.connection_type)}${p.connection_url ? ' · ' + esc(p.connection_url) : ''}` : '<span class="muted">not connected</span>';
      const err = p.telemetry_last_error ? `<div class="tag bad" title="${esc(p.telemetry_last_error)}">sync error</div>` : '';
      return `<tr><td>${esc(p.name)}</td><td>${esc(p.manufacturer || "-")}</td><td>${esc(p.nozzle_diameter_mm ?? "-")} mm</td>
      <td>${p.average_power_w ? esc(p.average_power_w) + " W" : "-"}</td>
      <td>${money(p.purchase_price, p.currency)}</td><td>${p.lifetime_operating_hours ? esc(p.lifetime_operating_hours) + " h" : "-"}</td>
      <td>${hrs}${p.telemetry_last_synced_at ? `<div class="muted">synced ${fmtDate(p.telemetry_last_synced_at)}</div>` : ''}${err}</td>
      <td>${conn}<div class="toolbar" style="margin-top:4px"><button class="ghost" data-psync="${p.id}">Sync</button> <button class="ghost" data-pedit="${p.id}">Connection</button> <button class="ghost" data-phours="${p.id}">Set hours</button></div></td>
      <td><button class="ghost" data-pdel="${p.id}" title="Marks inactive; history is kept">Retire</button></td></tr>`; }).join("")}</tbody></table>` : '<div class="muted">No printers yet. Press "Find my printers and profiles" on the Slicer setup page, or add one by hand below.</div>';
  document.querySelectorAll("[data-pdel]").forEach((b) => b.onclick = async () => { await api(`/api/printers/${b.dataset.pdel}`, { method: "DELETE" }); loadPrinters(); });
  document.querySelectorAll("[data-psync]").forEach((b) => b.onclick = async () => { b.disabled = true; b.textContent = 'Syncing...'; try { const r = await api(`/api/printers/${b.dataset.psync}/sync-telemetry`, {method:'POST'}); if(!r.ok) alert(r.error||'Sync failed'); } catch(e){ alert(e.message); } await loadPrinters(); });
  document.querySelectorAll("[data-pedit]").forEach((b) => b.onclick = () => editPrinterConnection(items.find(p=>String(p.id)===String(b.dataset.pedit))));
  document.querySelectorAll("[data-phours]").forEach((b) => b.onclick = async () => {
    const p = items.find(x => String(x.id) === String(b.dataset.phours));
    if (!p) return;
    const cur = p.total_print_seconds != null ? (p.total_print_seconds / 3600).toFixed(2) : '';
    const v = prompt(`Total print hours for ${p.name} (manual override):`, cur);
    if (v === null || v.trim() === '') return;
    const hours = Number(v);
    if (!Number.isFinite(hours) || hours < 0) { alert('Enter a valid number of hours'); return; }
    try {
      await api(`/api/printers/${p.id}`, {method:'PUT', body:{total_print_seconds: Math.round(hours * 3600)}});
      await loadPrinters();
    } catch (e) { alert(e.message); }
  });
}

function editPrinterConnection(p) {
  if (!p) return;
  const type = prompt(`Connection type for ${p.name} (moonraker, bambu_lan, bambu_cloud, or blank to clear):`, p.connection_type || (p.model === 'U1' ? 'moonraker' : 'bambu_lan'));
  if (type === null) return;
  const connection_type = type.trim() || null;
  let connection_url = p.connection_url || '';
  let connection_config_json = p.connection_config_json || {};
  if (connection_type === 'moonraker') {
    const url = prompt('Moonraker base URL (e.g. http://192.168.1.50:7125):', connection_url || 'http://');
    if (url === null) return;
    connection_url = url.trim();
  } else if (connection_type === 'bambu_lan') {
    const host = prompt('Printer IP/host (LAN):', connection_config_json.host || connection_url || '');
    if (host === null) return;
    const access = prompt('LAN access code (from printer screen):', connection_config_json.access_code ? '***' : '');
    if (access === null) return;
    const serial = prompt('Printer serial number:', connection_config_json.serial || connection_config_json.device_id || '');
    if (serial === null) return;
    connection_config_json = { ...connection_config_json, host: host.trim(), serial: serial.trim() };
    if (access.trim() && access.trim() !== '***') connection_config_json.access_code = access.trim();
    connection_url = host.trim();
  } else if (connection_type === 'bambu_cloud') {
    const serial = prompt('Bambu device serial/dev_id:', connection_config_json.device_id || connection_config_json.serial || '');
    if (serial === null) return;
    const token = prompt('Bambu access token (leave blank to keep existing; use "Connect Bambu Cloud" to get one):', connection_config_json.access_token ? '***' : '');
    if (token === null) return;
    connection_config_json = { ...connection_config_json, device_id: serial.trim() };
    if (token.trim() && token.trim() !== '***') connection_config_json.access_token = token.trim();
    connection_url = null;
  } else {
    connection_url = null; connection_config_json = null;
  }
  api(`/api/printers/${p.id}`, {method:'PUT', body:{connection_type, connection_url, connection_config_json}})
    .then(loadPrinters).catch(e=>alert(e.message));
}

async function detectPrinters() {
  const out = document.getElementById('pr-detect-out');
  const btn = document.getElementById('pr-detect');
  btn.disabled = true; out.textContent = 'Scanning local network for Moonraker printers...';
  try {
    const r = await api('/api/printers/discover', {method:'POST'});
    const notes = (r.notes || []).map(n => `<div class="muted">${esc(n)}</div>`).join('');
    if (!r.items || !r.items.length) {
      out.innerHTML = `<span class="tag warn">No Moonraker printers found.</span>${notes}`;
    } else {
      out.innerHTML = `<span class="tag ok">Found ${r.items.length} printer(s).</span>${notes}` +
        `<table style="margin-top:8px"><thead><tr><th>Name</th><th>Type</th><th>URL</th><th>Status</th><th></th></tr></thead><tbody>` +
        r.items.map((it, idx) => `<tr>
          <td>${esc(it.name || 'Printer')}</td>
          <td>${esc(it.connection_type)}</td>
          <td class="mono">${esc(it.connection_url || '-')}</td>
          <td>${it.already_configured ? '<span class="tag ok">already configured</span>' : '<span class="tag">new</span>'}</td>
          <td>${it.already_configured ? '' : `<button class="ghost" data-dadd="${idx}">Add printer</button>`}</td>
        </tr>`).join('') + `</tbody></table>`;
      out.querySelectorAll('[data-dadd]').forEach(b => b.onclick = async () => {
        const it = r.items[Number(b.dataset.dadd)];
        const name = prompt('Printer name:', it.name || 'Moonraker printer');
        if (name === null) return;
        try {
          await api('/api/printers', {method:'POST', body:{name: name.trim() || it.name || 'Printer', connection_type: it.connection_type, connection_url: it.connection_url}});
          await loadPrinters();
          b.textContent = 'Added';
          b.disabled = true;
        } catch (e) { alert(e.message); }
      });
    }
  } catch (e) {
    out.innerHTML = `<span class="tag bad">${esc(e.message)}</span>`;
  } finally {
    btn.disabled = false;
  }
}

async function connectBambuCloud() {
  const out = document.getElementById('pr-detect-out');
  const email = prompt('Bambu Lab account email:');
  if (!email) return;
  const password = prompt('Bambu Lab password (leave blank to use email verification code):', '');
  if (password === null) return;
  out.textContent = 'Signing in to Bambu Cloud...';
  try {
    let login = await api('/api/printers/bambu/login', {method:'POST', body:{email: email.trim(), password: password}});
    let token = login.access_token;
    if (!token && login.needs_verification_code) {
      const code = prompt('Verification code sent by Bambu (check email). Enter code:');
      if (!code) return;
      const v = await api('/api/printers/bambu/verify', {method:'POST', body:{email: email.trim(), code: code.trim()}});
      token = v.access_token;
    }
    if (!token) throw new Error(login.message || 'No access token returned');
    out.textContent = 'Fetching Bambu devices...';
    const devs = await api('/api/printers/bambu/devices', {method:'POST', body:{access_token: token}});
    const items = devs.items || [];
    if (!items.length) {
      out.innerHTML = '<span class="tag warn">No Bambu devices found on this account.</span>';
      return;
    }
    out.innerHTML = `<span class="tag ok">Found ${items.length} Bambu device(s).</span>` +
      `<table style="margin-top:8px"><thead><tr><th>Name</th><th>Model</th><th>Serial</th><th></th></tr></thead><tbody>` +
      items.map((it, idx) => `<tr>
        <td>${esc(it.name || 'Bambu printer')}</td><td>${esc(it.model || '-')}</td><td class="mono">${esc(it.device_id || '-')}</td>
        <td><button class="ghost" data-badd="${idx}">Add as cloud</button> <button class="ghost" data-blan="${idx}">Add as LAN</button></td>
      </tr>`).join('') + `</tbody></table>`;
    out.querySelectorAll('[data-badd]').forEach(b => b.onclick = async () => {
      const it = items[Number(b.dataset.badd)];
      try {
        await api('/api/printers', {method:'POST', body:{name: it.name || 'Bambu printer', manufacturer: 'Bambu Lab', model: it.model || null,
          connection_type: 'bambu_cloud', connection_config_json: {device_id: it.device_id, access_token: token}}});
        await loadPrinters(); b.textContent = 'Added'; b.disabled = true;
      } catch (e) { alert(e.message); }
    });
    out.querySelectorAll('[data-blan]').forEach(b => b.onclick = async () => {
      const it = items[Number(b.dataset.blan)];
      const host = prompt(`Printer IP for ${it.name || it.device_id}:`, '');
      if (host === null) return;
      const access = prompt('LAN access code (from printer screen):', '');
      if (access === null) return;
      try {
        await api('/api/printers', {method:'POST', body:{name: it.name || 'Bambu printer', manufacturer: 'Bambu Lab', model: it.model || null,
          connection_type: 'bambu_lan', connection_url: host.trim(),
          connection_config_json: {host: host.trim(), access_code: access.trim(), serial: it.device_id, access_token: token}}});
        await loadPrinters(); b.textContent = 'Added'; b.disabled = true;
      } catch (e) { alert(e.message); }
    });
  } catch (e) {
    out.innerHTML = `<span class="tag bad">${esc(e.message)}</span>`;
  }
}

async function addPrinter() {
  const msg = document.getElementById("pn-msg");
  const body = { name: document.getElementById("pn-name").value, manufacturer: numOrNull("pn-mfr"),
    nozzle_diameter_mm: numOrNull("pn-nozzle"), average_power_w: numOrNull("pn-power"), purchase_price: numOrNull("pn-price"),
    lifetime_operating_hours: numOrNull("pn-life"), maintenance_per_hour: numOrNull("pn-maint") };
  for (const k of ["nozzle_diameter_mm", "average_power_w", "lifetime_operating_hours"]) if (body[k] !== null) body[k] = Number(body[k]);
  try { await api("/api/printers", { method: "POST", body }); msg.innerHTML = '<span class="tag ok">Added</span>'; await loadPrinters(); }
  catch (e) { msg.innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; }
}

