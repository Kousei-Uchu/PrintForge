"use strict";

function barRows(rows, labelKey, valueKey, fmt) {
  const max = Math.max(1, ...rows.map((r) => Number(r[valueKey]) || 0));
  return rows.map((r) => `<div class="bar-row"><div class="bar-label">${esc(r[labelKey])}</div>
    <div class="bar"><div class="bar-fill" style="width:${((Number(r[valueKey]) || 0) / max * 100).toFixed(1)}%"></div></div>
    <div class="bar-val">${esc(fmt ? fmt(r[valueKey]) : r[valueKey])}</div></div>`).join("") || '<div class="muted">No data yet.</div>';
}

async function renderAnalytics(view) {
  const o = await api("/api/analytics/overview");
  const p = o.production, jobs = o.jobs_last_30_days;
  const card = (n, l) => `<div class="card"><div class="n">${esc(n)}</div><div class="l">${esc(l)}</div></div>`;
  view.innerHTML = `
    <div class="banner">${esc(o.label)}</div>
    <div class="cards">
      ${card(p.products_with_statistics, "products with print data")}
      ${card(p.average_estimated_time_seconds ? fmtDuration(p.average_estimated_time_seconds) : "-", "average estimated print time")}
      ${card(p.total_estimated_filament_g !== null ? Math.round(p.total_estimated_filament_g) + " g" : "-", "estimated filament, all slices")}
      ${card(p.products_with_model_but_no_print_data, "matched but not sliced yet")}
      ${card(o.pending_approvals, "approvals waiting")}
    </div>
    <div class="panel"><h2>Progress through the catalogue</h2>${barRows(o.funnel, "step", "count")}</div>
    <div class="agent-grid2">
      <div class="panel"><h2>Estimated print time</h2>${barRows(o.print_time_buckets, "label", "count")}</div>
      <div class="panel"><h2>Estimated filament by material / colour</h2>
        ${barRows(Object.entries(p.material_consumption_g).slice(0, 10).map(([k, v]) => ({ k, v })), "k", "v", (v) => v + " g")}</div>
    </div>
    <div class="panel"><h2>Most expensive products (calculated unit cost)</h2>
      ${p.most_expensive_products.length ? `<table><tbody>${p.most_expensive_products.map((c) => `<tr><td>${esc(c.title)}</td>
        <td>${esc(c.unit_cost)} ${esc(c.currency)}</td><td>${c.complete ? "" : '<span class="tag warn">partial</span>'}</td></tr>`).join("")}</tbody></table>` : '<div class="muted">No costs calculated yet.</div>'}</div>
    <div class="panel"><h2>Jobs, last 30 days</h2>
      ${Object.entries(jobs.by_status).map(([k, v]) => `<span class="tag">${esc(k)}: ${v}</span> `).join("") || '<span class="muted">No jobs yet.</span>'}
      ${jobs.recent_failures.map((f) => `<div class="cand"><span class="tag bad">failed</span> #${f.id} ${esc(f.task_type)} <span class="muted">${esc(f.message || "")}</span></div>`).join("")}</div>
    <div class="panel"><h2>Matching and files</h2>
      ${Object.entries(o.matching).map(([k, v]) => `<span class="tag">${esc(k)}: ${v}</span> `).join("") || '<span class="muted">No matches yet.</span>'}
      <div class="muted" style="margin-top:6px">${o.assets.total} indexed assets; ${Object.entries(o.assets.by_availability).map(([k, v]) => `${esc(k)} ${v}`).join(", ")}.
        ${o.equipment.printers} printer(s), ${o.equipment.filaments} filament(s) set up.</div></div>`;
}

const POWER_FIELDS = ["power_table", "power_mode", "power_hard_w", "power_percent"];

function renderPowerPanel(box, s) {
  const prod = s.config.production, table = prod.power_table.map((e) => ({ ...e }));
  let mode = prod.power_mode, pct = prod.power_percent, hard = prod.power_hard_w, seq = 0;
  box.innerHTML = `<h2>Electricity: how much power your printers use</h2>
    <div class="lead">Forge uses these numbers to add an electricity cost to each print. <b>If you're not sure, leave them as they are.</b> The defaults are sensible.
      The figures are the makers' published ones, except the Snapmaker U1's average, which is a guess of 200 W.</div>
    <table style="margin-top:8px"><thead><tr><th>Printer</th><th>Used when slicing with</th><th>Average (watts)</th><th>Maximum (watts)</th><th>Where the number came from</th></tr></thead><tbody>${table.map((e, i) => `<tr>
      <td>${esc(e.label)}</td><td>${e.group === "bambu" ? "Bambu Studio jobs" : "OrcaSlicer jobs"}</td>
      <td><input data-pa="${i}" value="${e.average_w ?? ""}" size="6"></td><td><input data-pm="${i}" value="${e.max_w ?? ""}" size="6"></td>
      <td class="muted" style="font-size:12px">${esc(e.source)}</td></tr>`).join("")}</tbody></table>
    <details class="more"><summary>Advanced: how cautious should the estimate be?</summary>
    <div class="help">A printer draws more power while heating than while printing. Slide toward "Maximum" to assume more power is used (a safer, higher cost). Leave it near "Average" for a typical figure.</div>
    <div class="toolbar"><span>Average</span><input type="range" id="pw-slider" min="0" max="100" step="1" style="width:260px"><span>Maximum</span>
      <input id="pw-pct" size="5"> % of the way &nbsp;or&nbsp; <input id="pw-w" size="6"> W (hard value)</div>
    <div id="pw-result" class="muted"></div>
    <div class="help">The percentage and the watts box are two ways to set the same thing. Whichever you change last is used (currently: <b id="pw-mode"></b>).</div></details>
    <div class="toolbar"><button class="primary" id="pw-save">Save power settings</button><span id="pw-msg" class="muted"></span></div>`;
  const $ = (id) => box.querySelector("#" + id);
  const readTable = () => { box.querySelectorAll("[data-pa]").forEach((el) => { const v = el.value.trim(); table[el.dataset.pa].average_w = v === "" ? null : Number(v); });
    box.querySelectorAll("[data-pm]").forEach((el) => { const v = el.value.trim(); table[el.dataset.pm].max_w = v === "" ? null : Number(v); }); };
  async function refresh() {
    const my = ++seq;
    let r;
    try { r = await api("/api/production/power-preview", { method: "POST", body: { power_mode: mode, power_hard_w: hard, power_percent: pct, power_table: table } }); }
    catch (e) { $("pw-result").textContent = e.message; return; }
    if (my !== seq) return;
    $("pw-mode").textContent = mode === "percent" ? "percent" : "hard watts";
    const g = r.groups;
    $("pw-result").innerHTML = ["bambu", "orca"].map((k) => { const x = g[k], name = k === "bambu" ? "Bambu Studio jobs" : "OrcaSlicer jobs";
      return x.watts === null ? `${name}: no figure` : `${name}: <b>${x.watts} W</b> (average ${x.table_average_w} W, maximum ${x.table_max_w} W${x.percent_equivalent !== undefined && x.percent_equivalent !== null ? `, ${(x.percent_equivalent * 100).toFixed(1)}% of the way` : ""})`; }).join(" &nbsp;|&nbsp; ");
  }
  const sync = () => { $("pw-slider").value = Math.round(pct * 100); $("pw-pct").value = (pct * 100).toFixed(1).replace(/\.0$/, ""); $("pw-w").value = hard; };
  $("pw-slider").oninput = () => { mode = "percent"; pct = Number($("pw-slider").value) / 100; $("pw-pct").value = (pct * 100).toFixed(0); refresh(); };
  $("pw-pct").onchange = () => { const v = Number($("pw-pct").value); if (!isFinite(v)) return; mode = "percent"; pct = Math.min(1, Math.max(0, v / 100)); sync(); refresh(); };
  $("pw-w").onchange = () => { const v = Number($("pw-w").value); if (!isFinite(v) || v < 0) return; mode = "watts"; hard = v; refresh(); };
  box.querySelectorAll("[data-pa],[data-pm]").forEach((el) => el.onchange = () => { readTable(); refresh(); });
  $("pw-save").onclick = async () => {
    readTable();
    try { await api("/api/settings/production", { method: "PUT", body: { values: { power_table: table, power_mode: mode, power_hard_w: hard, power_percent: pct } } });
      $("pw-msg").innerHTML = '<span class="tag ok">Saved</span>'; } catch (e) { $("pw-msg").innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; }
  };
  sync(); refresh();
}

async function renderSettings(view) {
  const s = await api("/api/settings");
  const forms = Object.entries(s.editable).map(([section, fields]) => {
    const cur = s.config[section];
    const rows = fields.filter((f) => !(section === "production" && POWER_FIELDS.includes(f))).map((f) => {
      const v = cur[f], ov = s.overrides[section] && f in s.overrides[section];
      const input = typeof v === "boolean" ? `<input type="checkbox" data-f="${f}" ${v ? "checked" : ""}>`
        : (v !== null && typeof v === "object") ? `<textarea data-f="${f}" data-json="1" rows="2">${esc(JSON.stringify(v))}</textarea>`
        : `<input data-f="${f}" data-num="${typeof v === "number" || v === null ? 1 : 0}" value="${esc(v ?? "")}" placeholder="${v === null ? "not set" : ""}">`;
      return `<div class="set-row"><label>${esc(f)} ${ov ? '<span class="tag warn">changed here</span>' : ""}</label>${input}</div>`;
    }).join("");
    return `<div class="panel" data-section="${section}"><h2>${esc(section)}</h2>${rows}
      <div class="toolbar"><button data-save="${section}">Save</button><button class="ghost" data-reset="${section}">Reset to config.yaml</button>
        <span class="muted" data-msg></span></div></div>`;
  }).join("");
  const powerPanel = `<div class="panel" id="power-panel"></div>`;
  view.innerHTML = `${powerPanel}<details class="more"><summary>Advanced settings (most people never need these)</summary>
    <div class="banner">${esc(s.note)} Changes made here are kept in Forge's database and last across restarts. Your config.yaml file is not rewritten.
    <br><span class="muted">Loaded from: ${esc(s.source || "built-in defaults")}</span></div>${forms}</details>
    <div class="panel"><h2>Read-only configuration</h2><details><summary>Show effective configuration</summary><pre>${esc(JSON.stringify(s.config, null, 2))}</pre></details></div>`;
  renderPowerPanel(document.getElementById("power-panel"), s);
  view.querySelectorAll("[data-save]").forEach((b) => b.onclick = async () => {
    const box = b.closest(".panel"), msg = box.querySelector("[data-msg]"), values = {};
    try {
      box.querySelectorAll("[data-f]").forEach((el) => {
        const f = el.dataset.f;
        if (el.type === "checkbox") values[f] = el.checked;
        else if (el.dataset.json) values[f] = JSON.parse(el.value || "null");
        else if (el.dataset.num === "1") values[f] = el.value.trim() === "" ? null : Number(el.value);
        else values[f] = el.value;
      });
      await api(`/api/settings/${b.dataset.save}`, { method: "PUT", body: { values } });
      msg.textContent = "Saved."; setTimeout(() => renderSettings(view), 600);
    } catch (e) { msg.textContent = e.message; }
  });
  view.querySelectorAll("[data-reset]").forEach((b) => b.onclick = async () => {
    await api(`/api/settings/${b.dataset.reset}`, { method: "DELETE" }); renderSettings(view);
  });
}
