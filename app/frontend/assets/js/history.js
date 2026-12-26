"use strict";

async function renderHistory(view) {
  view.innerHTML = `<div class="panel"><div class="toolbar"><h2 style="margin:0">Syncs and scans</h2>
      <select id="hs-kind"><option value="all">All</option><option value="shopify_sync">Shopify sync</option><option value="scan">file scans</option></select></div>
      <div class="help">Every time Forge updated products from Shopify or scanned for files.</div><div id="hs-list"></div></div>
    <div class="panel"><div class="toolbar"><h2 style="margin:0">Change log</h2>
      <select id="au-actor"><option value="">Anyone</option><option>user</option><option>ai_tool_call</option><option>background_worker</option></select>
      <input id="au-action" placeholder="action, e.g. tool.* or settings.*" size="26"></div><div class="help">Every change Forge made, and who asked for it. Mostly useful if something looks wrong.</div><div id="au-list"></div></div>
    <div class="panel"><h2>Reports</h2><div class="toolbar"><a class="btn" href="/api/reports/production" target="_blank">Printable production report</a>
      <a class="btn" href="/api/production/export?format=csv">Spreadsheet (CSV)</a><a class="btn" href="/api/production/export?format=json">Data (JSON)</a></div></div>`;
  const load = async () => {
    const k = document.getElementById("hs-kind").value;
    const { items } = await api(`/api/history?kind=${k}&limit=50`);
    if (!items.length) { document.getElementById("hs-list").innerHTML = '<div class="muted">Nothing yet. A line is added each time you update from Shopify or scan for files.</div>'; return; }
    document.getElementById("hs-list").innerHTML = `<table><thead><tr><th>Kind</th><th>#</th><th>Status</th><th>Mode</th><th>Started</th><th>Finished</th><th>Result</th></tr></thead><tbody>` +
      items.map((r) => `<tr><td>${esc(r.kind)}</td><td>${r.id}</td><td>${jobTag(r.status === "interrupted" ? "failed" : r.status)}${r.status === "interrupted" ? " interrupted" : ""}</td>
        <td>${esc(r.mode)}</td><td>${fmtDate(r.started_at)}</td><td>${fmtDate(r.finished_at)}</td>
        <td class="muted">${r.error ? `<span class="tag bad">${esc(r.error)}</span>` : esc(Object.entries(r.summary).filter(([, v]) => typeof v !== "object").map(([a, b]) => `${a}: ${b}`).join(", "))}</td></tr>`).join("") + "</tbody></table>";
  };
  const loadAudit = async () => {
    const a = document.getElementById("au-actor").value, act = document.getElementById("au-action").value.trim();
    const { items } = await api(`/api/audit?limit=100${a ? "&actor_type=" + a : ""}${act ? "&action=" + encodeURIComponent(act) : ""}`);
    if (!items.length) { document.getElementById("au-list").innerHTML = '<div class="muted">Nothing recorded yet.</div>'; return; }
    document.getElementById("au-list").innerHTML = `<table><tbody>` + items.map((r) => `<tr><td>${fmtDate(r.at)}</td><td>${esc(r.actor_type)}</td><td><code>${esc(r.action)}</code></td>
      <td class="muted">${esc(r.resource || "")}</td></tr>`).join("") + "</tbody></table>";
  };
  document.getElementById("hs-kind").onchange = load;
  document.getElementById("au-actor").onchange = loadAudit; document.getElementById("au-action").onchange = loadAudit;
  await Promise.all([load(), loadAudit()]);
}
