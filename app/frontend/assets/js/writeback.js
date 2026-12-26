"use strict";

/* Shopify write-back panel (spec 7.5). Off by default; a plan is always reviewed before anything is sent. */
let wbPoll = null;

const WB_ACTION = { new: "will create", update: "will update", unchanged: "unchanged", skip: "skipped (unknown)", blocked: "blocked",
  conflict: "conflict (left alone)", written: "written", failed: "failed" };

function wbRunTag(status) {
  const cls = status === "completed" ? "ok" : ["failed", "cancelled"].includes(status) ? "bad" : "warn";
  return `<span class="tag ${cls}">${esc(status.replace(/_/g, " "))}</span>`;
}

function wbValue(f) {
  if (f.value === null || f.value === undefined) return "-";
  if (f.type === "money") { try { const m = JSON.parse(f.value); return `${esc(m.amount)} ${esc(m.currency_code)}`; } catch (_) { /* fall through */ } }
  return esc(f.value);
}

async function renderWriteback() {
  const box = document.getElementById("wb-panel");
  if (!box) return;
  let st;
  try { st = await api("/api/shopify/writeback/status"); } catch (e) { box.innerHTML = `<div class="empty">${esc(e.message)}</div>`; return; }
  const state = st.writes_allowed ? `<span class="tag ok">enabled</span>` : `<span class="tag">off</span>`;
  let gate;
  if (!st.operator_enabled) {
    gate = `<p class="muted">Switched off in <code>config.yaml</code> (<code>shopify.write_back_enabled: false</code>). Forge only reads Shopify.
      To allow writing, set it to <code>true</code>, give the Shopify token the <code>write_products</code> scope, and restart Forge. You will then still have to approve it here.</p>`;
  } else if (!st.user_approved) {
    gate = `<p>Write-back is allowed by the operator but <strong>not approved</strong> yet. Once approved, Forge can write only these product metafields
      (namespace <code>${esc(st.namespace)}</code>) after you review and approve each plan. Required token scope: ${esc(st.required_scope)}.</p>
      <div class="toolbar"><input id="wb-phrase" size="28" placeholder="type: ${esc(st.confirm_phrase)}" autocomplete="off">
      <button class="primary" id="wb-enable">Approve write-back</button></div><div id="wb-msg" class="muted"></div>`;
  } else {
    gate = `<div class="toolbar"><span class="muted">Approved by ${esc(st.approved_by)} on ${fmtDate(st.approved_at)}</span>
      <button id="wb-defs-check">Check definitions</button><button id="wb-defs">Create missing definitions</button>
      <button class="primary" id="wb-plan">Preview plan</button><button class="ghost" id="wb-disable">Turn off</button></div><div id="wb-msg" class="muted"></div>`;
  }
  const fields = `<table><thead><tr><th>Metafield</th><th>Type</th><th>Meaning</th></tr></thead><tbody>${st.fields.map((f) =>
    `<tr><td><code>${esc(st.namespace)}.${esc(f.key)}</code></td><td>${esc(f.type)}</td><td class="muted">${esc(f.description)}</td></tr>`).join("")}</tbody></table>`;
  const unconfirmed = st.slicer_numbers_confirmed ? "" :
    `<p><span class="tag warn">unconfirmed slicer numbers</span> Time, filament and cost fields stay blocked until <code>production.slicer_mapping_confirmed</code> is set (Settings).</p>`;
  box.innerHTML = `<details ${st.operator_enabled || st.latest_run ? "open" : ""}><summary><strong>Shopify write-back</strong> ${state}
      <span class="muted">· ${st.tracked_values} value(s) tracked</span></summary>
    <div style="margin-top:10px">${gate}${unconfirmed}<details><summary class="muted">Metafields Forge may write</summary>${fields}</details>
    <div id="wb-plan-view"></div><div id="wb-runs"></div></div></details>`;
  const msg = (h) => { const m = document.getElementById("wb-msg"); if (m) m.innerHTML = h; };
  const on = (id, fn) => { const el = document.getElementById(id); if (el) el.addEventListener("click", async () => {
    el.disabled = true; try { await fn(); } catch (e) { msg(`<span class="tag bad">${esc(e.message)}</span>`); } finally { el.disabled = false; } }); };
  on("wb-enable", async () => {
    await api("/api/shopify/writeback/enable", { method: "POST", body: { confirm: document.getElementById("wb-phrase").value } });
    await renderWriteback();
  });
  on("wb-disable", async () => { await api("/api/shopify/writeback/disable", { method: "POST" }); await renderWriteback(); });
  on("wb-defs-check", async () => {
    const r = await api("/api/shopify/writeback/definitions");
    msg(r.ok ? Object.entries(r.definitions).map(([k, v]) => `<code>${esc(k)}</code> ${v.state === "present" ? '<span class="tag ok">ok</span>' :
      v.state === "missing" ? '<span class="tag warn">missing</span>' : `<span class="tag bad">type is ${esc(v.existing_type)}</span>`}`).join(" · ")
      : `<span class="tag bad">${esc(r.error)}</span>`);
  });
  on("wb-defs", async () => {
    const r = await api("/api/shopify/writeback/definitions", { method: "POST" });
    msg(r.ok ? Object.entries(r.results).map(([k, v]) => `<code>${esc(k)}</code> ${esc(v.result)}`).join(" · ") : `<span class="tag bad">${esc(r.error)}</span>`);
  });
  on("wb-plan", async () => { const run = await api("/api/shopify/writeback/plan", { method: "POST", body: {} }); showWbPlan(run, st); await loadWbRuns(st); });
  await loadWbRuns(st);
}

function showWbPlan(run, st) {
  const view = document.getElementById("wb-plan-view");
  if (!view) return;
  const s = run.summary || {};
  const rows = (run.items || []).filter((i) => i.status !== "nothing_to_do").flatMap((i) => i.fields.filter((f) => f.action !== "unchanged")
    .map((f) => `<tr><td>${esc(i.title)}</td><td><code>${esc(f.key)}</code></td><td>${wbValue(f)}</td><td>${esc(WB_ACTION[f.action] || f.action)}${f.reason ? `<div class="muted">${esc(f.reason)}</div>` : ""}</td></tr>`));
  const can = st.writes_allowed && s.metafields_to_write > 0 && run.status === "planned";
  view.innerHTML = `<h3>Plan #${run.id} ${wbRunTag(run.status)}</h3>
    <p>${s.products_considered} product(s) with a recommended configuration · <strong>${s.metafields_to_write}</strong> metafield(s) to write ·
      ${s.fields.unchanged} unchanged · ${s.fields.blocked} blocked · ${s.fields.skip} skipped (unknown value). <span class="muted">Nothing has been sent to Shopify.</span></p>
    ${(s.warnings || []).map((w) => `<p><span class="tag warn">${esc(w)}</span></p>`).join("")}
    ${rows.length ? `<table><thead><tr><th>Product</th><th>Metafield</th><th>Value</th><th>Action</th></tr></thead><tbody>${rows.slice(0, 200).join("")}</tbody></table>
      ${rows.length > 200 ? `<p class="muted">Showing the first 200 of ${rows.length} rows.</p>` : ""}` : `<div class="empty">Nothing to write.</div>`}
    ${can ? `<div class="toolbar"><button class="primary" id="wb-apply">Approve this plan and write ${s.metafields_to_write} metafield(s) to Shopify</button>
      <button class="ghost" id="wb-cancel-plan">Discard</button></div>` : ""}<div id="wb-apply-msg"></div>`;
  const apply = document.getElementById("wb-apply");
  if (apply) apply.addEventListener("click", async () => {
    if (!confirm(`Write ${s.metafields_to_write} metafield(s) to your live Shopify store?\n\nOnly the forge.* metafields are touched, values changed in Shopify since Forge last wrote them are left alone.`)) return;
    apply.disabled = true;
    try { await api(`/api/shopify/writeback/runs/${run.id}/apply`, { method: "POST" }); pollWbRun(run.id, st); }
    catch (e) { document.getElementById("wb-apply-msg").innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; apply.disabled = false; }
  });
  const cancel = document.getElementById("wb-cancel-plan");
  if (cancel) cancel.addEventListener("click", async () => { await api(`/api/shopify/writeback/runs/${run.id}/cancel`, { method: "POST" }); view.innerHTML = ""; await loadWbRuns(st); });
}

function pollWbRun(id, st) {
  clearInterval(wbPoll);
  const tick = async () => {
    const run = await api(`/api/shopify/writeback/runs/${id}`).catch(() => null);
    const m = document.getElementById("wb-apply-msg");
    if (!run || !m) { clearInterval(wbPoll); return; }
    if (["queued", "running"].includes(run.status)) { m.innerHTML = `${wbRunTag(run.status)} writing...`; return; }
    clearInterval(wbPoll);
    const r = (run.summary && run.summary.result) || {};
    m.innerHTML = `${wbRunTag(run.status)} written ${r.written ?? 0}, conflicts ${r.conflicts ?? 0}, blocked ${r.blocked ?? 0}, failed ${r.failed ?? 0}` +
      (run.error ? ` <span class="tag bad">${esc(run.error)}</span>` : "");
    await loadWbRuns(st);
  };
  wbPoll = setInterval(tick, 1000); tick();
}

async function loadWbRuns(st) {
  const box = document.getElementById("wb-runs");
  if (!box) return;
  const { items } = await api("/api/shopify/writeback/runs?limit=8").catch(() => ({ items: [] }));
  if (!items.length) { box.innerHTML = ""; return; }
  box.innerHTML = `<h3>Recent plans and runs</h3><table><thead><tr><th>#</th><th>Status</th><th>Created</th><th>Approved by</th><th>Result</th></tr></thead><tbody>` +
    items.map((r) => { const x = (r.summary && r.summary.result) || {};
      return `<tr><td><a href="#" data-wb-run="${r.id}">${r.id}</a></td><td>${wbRunTag(r.status)}${r.stale ? ' <span class="tag warn">stale</span>' : ""}</td><td>${fmtDate(r.created_at)}</td>
      <td>${esc(r.approved_by || "-")}</td><td class="muted">${r.error ? esc(r.error) : x.written !== undefined ? `written ${x.written}, conflicts ${x.conflicts}, blocked ${x.blocked}, failed ${x.failed}` : `${(r.summary || {}).metafields_to_write ?? 0} to write`}</td></tr>`; }).join("") + "</tbody></table>";
  box.querySelectorAll("[data-wb-run]").forEach((a) => a.addEventListener("click", async (ev) => {
    ev.preventDefault(); showWbPlan(await api(`/api/shopify/writeback/runs/${a.dataset.wbRun}?limit=500`), st);
  }));
}
