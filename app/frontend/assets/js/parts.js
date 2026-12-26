"use strict";
/* Additional parts: parts bought from other stores with several purchase options (per unit = total cost / quantity), the owner's stock
   count (an append-only ledger on the server), and per-product part slots (see productPartSlots, used by the product drawer). */

let partEditing = null;

async function renderParts(view) {
  view.innerHTML = `
    <div class="banner">Use this for things you buy and add to a product, like switches, magnets or screws. Add a part with the price of a pack (for example, 110 switches for $24).
      Forge works out the cost of one. Then open a product and add the part to it, and its cost is included in that product's cost.</div>
    <div class="panel"><h2>Your parts</h2><div class="toolbar"><label><input type="checkbox" id="pt-inactive"> show retired ones</label>
      <button class="primary" id="pt-new">New part</button></div><div id="pt-list"></div></div>
    <div id="pt-editor"></div>`;
  document.getElementById("pt-new").onclick = () => openPartEditor(null);
  document.getElementById("pt-inactive").onchange = loadPartList;
  await loadPartList();
}

async function loadPartList() {
  const { items } = await api(`/api/parts?include_inactive=${document.getElementById("pt-inactive").checked}`);
  document.getElementById("pt-list").innerHTML = items.length ? `<table><thead><tr><th>Name</th><th>In stock</th><th>Cost per unit</th><th>Options</th><th></th></tr></thead><tbody>
    ${items.map((p) => `<tr><td>${esc(p.name)} ${p.is_active ? "" : '<span class="tag">retired</span>'}</td><td>${p.stock}</td>
      <td>${p.unit_cost === null ? `<span class="tag warn" title="${esc(p.unit_cost_note || "")}">unknown</span>` : esc(trimCost(p.unit_cost)) + " " + esc(p.unit_cost_currency || "")}</td>
      <td>${p.options.length}</td><td><button class="ghost" data-pedit="${p.id}">Edit</button>
      ${p.is_active ? `<button class="ghost" data-pdel="${p.id}">Retire</button>` : ""}</td></tr>`).join("")}</tbody></table>`
    : '<div class="muted">No parts yet. Add one, e.g. a 110 pack of switches for 110.</div>';
  document.querySelectorAll("[data-pedit]").forEach((b) => b.onclick = () => openPartEditor(Number(b.dataset.pedit)));
  document.querySelectorAll("[data-pdel]").forEach((b) => b.onclick = async () => { await api(`/api/parts/${b.dataset.pdel}`, { method: "DELETE" }); loadPartList(); });
}

function trimCost(v) { const n = Number(v); return Number.isFinite(n) ? String(Math.round(n * 10000) / 10000) : String(v); }

async function openPartEditor(id) {
  partEditing = id;
  const p = id ? await api(`/api/parts/${id}`) : { name: "", options: [], ledger: [], stock: 0 };
  const ed = document.getElementById("pt-editor");
  ed.innerHTML = `<div class="panel"><h2>${id ? "Edit part" : "New part"}</h2>
    <div class="set-row"><label>Name</label><input id="pt-name" value="${esc(p.name)}" style="width:60%"></div>
    <div class="set-row"><label>Product link</label><input id="pt-url" value="${esc(p.url || "")}" placeholder="https://..." style="width:60%"></div>
    <div class="set-row"><label>Image link</label><input id="pt-img" value="${esc(p.image_url || "")}" placeholder="https://..." style="width:60%"></div>
    <div class="set-row"><label>Notes</label><textarea id="pt-notes" rows="2" style="width:60%">${esc(p.notes || "")}</textarea></div>
    ${id ? "" : `<div class="set-row"><label>How many you have now</label><input id="pt-stock" type="number" min="0" value="0" style="width:100px"></div>
      <h3>First purchase option</h3>${optionRow("new", { quantity: "", total_cost: "", currency: "", label: "", url: "", is_selected: true }, false)}`}
    <div class="toolbar"><button class="primary" id="pt-save">${id ? "Save details" : "Create part"}</button>
      <button class="ghost" id="pt-close">Close</button><span id="pt-msg" class="muted"></span></div>
    <div id="pt-more"></div></div>`;
  document.getElementById("pt-close").onclick = () => { ed.innerHTML = ""; partEditing = null; };
  document.getElementById("pt-save").onclick = savePart;
  if (id) renderPartMore(p);
  ed.scrollIntoView({ behavior: "smooth" });
}

function optionRow(key, o, saved) {
  return `<div class="set-row" data-orow="${key}"><label>${saved ? esc(o.label || "Option") : "Pack"}</label><span>
    <input data-of="label" placeholder="label (e.g. 110 pack)" value="${esc(o.label || "")}" size="16">
    qty <input data-of="quantity" type="number" min="1" value="${esc(o.quantity)}" style="width:80px">
    total <input data-of="total_cost" value="${esc(o.total_cost)}" style="width:90px">
    <input data-of="currency" value="${esc(o.currency || "")}" placeholder="AUD" style="width:54px">
    <input data-of="url" value="${esc(o.url || "")}" placeholder="link" size="16">
    ${saved ? `<label title="Calculate this part's cost from this option"><input type="checkbox" data-of="is_selected" ${o.is_selected ? "checked" : ""}> use for cost</label>
      <span class="muted">= ${o.per_unit === null ? "?" : esc(trimCost(o.per_unit))} each</span>
      <button class="ghost" data-osave="${key}">Save</button><button class="ghost" data-odel="${key}">Delete</button>` : ""}</span></div>`;
}

function readOption(row) {
  const g = (k) => row.querySelector(`[data-of="${k}"]`), o = {};
  o.label = g("label").value.trim() || null;
  o.quantity = Number(g("quantity").value);
  o.total_cost = g("total_cost").value.trim();
  const cur = g("currency").value.trim(); if (cur) o.currency = cur;
  o.url = g("url").value.trim() || null;
  const sel = g("is_selected"); if (sel) o.is_selected = sel.checked;
  return o;
}

function renderPartMore(p) {
  const box = document.getElementById("pt-more");
  box.innerHTML = `<h3>Purchase options</h3>
    ${p.options.map((o) => optionRow(o.id, o, true)).join("") || '<div class="muted">No options yet: this part has no cost until you add one.</div>'}
    ${p.unit_cost === null ? `<div class="muted">Cost per unit: unknown (${esc(p.unit_cost_note || "")})</div>`
      : `<div><b>Cost per unit: ${esc(trimCost(p.unit_cost))} ${esc(p.unit_cost_currency || "")}</b> <span class="muted">(dearest option you ticked)</span></div>`}
    <h4>Add an option</h4>${optionRow("add", { quantity: "", total_cost: "", currency: "", label: "", url: "" }, false)}
    <button id="pt-addopt">Add option</button>
    <h3>Stock: ${p.stock}</h3>
    <div class="toolbar">set to <input id="st-count" type="number" min="0" style="width:90px"><button id="st-set">Set</button>
      or change by <input id="st-delta" type="number" style="width:90px" placeholder="+5 / -2"><button id="st-adj">Apply</button>
      <input id="st-note" placeholder="note (optional)" size="22"></div>
    <table><thead><tr><th>When</th><th>Change</th><th>Reason</th><th>Note</th></tr></thead><tbody>${(p.ledger || []).map((e) =>
      `<tr><td>${fmtDate(e.created_at)}</td><td>${e.delta > 0 ? "+" : ""}${e.delta}</td><td>${esc(e.reason)}</td><td>${esc(e.note || "")}</td></tr>`).join("")}</tbody></table>
    ${(p.used_in_slots || []).length ? `<h3>Used in</h3><p>${p.used_in_slots.map((s) => `slot "${esc(s.slot)}" (product ${s.product_id})`).join(", ")}</p>` : ""}`;
  const refresh = (np) => { renderPartMore(np); loadPartList(); };
  const guard = async (fn) => { const m = document.getElementById("pt-msg"); try { m.textContent = ""; refresh(await fn()); } catch (e) { m.textContent = e.message; } };
  box.querySelectorAll("[data-osave]").forEach((b) => b.onclick = () => guard(() =>
    api(`/api/parts/options/${b.dataset.osave}`, { method: "PUT", body: readOption(b.closest("[data-orow]")) })));
  box.querySelectorAll("[data-odel]").forEach((b) => b.onclick = () => guard(() => api(`/api/parts/options/${b.dataset.odel}`, { method: "DELETE" })));
  document.getElementById("pt-addopt").onclick = () => guard(() =>
    api(`/api/parts/${p.id}/options`, { method: "POST", body: readOption(box.querySelector('[data-orow="add"]')) }));
  const stock = (body) => guard(() => api(`/api/parts/${p.id}/stock`, { method: "POST", body: { ...body, note: document.getElementById("st-note").value.trim() || null } }));
  document.getElementById("st-set").onclick = () => stock({ count: Number(document.getElementById("st-count").value) });
  document.getElementById("st-adj").onclick = () => stock({ delta: Number(document.getElementById("st-delta").value) });
}

async function savePart() {
  const msg = document.getElementById("pt-msg");
  const body = { name: document.getElementById("pt-name").value.trim(), url: document.getElementById("pt-url").value.trim() || null,
    image_url: document.getElementById("pt-img").value.trim() || null, notes: document.getElementById("pt-notes").value.trim() || null };
  try {
    if (partEditing) { await api(`/api/parts/${partEditing}`, { method: "PUT", body }); msg.textContent = "Saved."; }
    else {
      body.stock = Number(document.getElementById("pt-stock").value || 0);
      const row = document.querySelector('#pt-editor [data-orow="new"]'), o = readOption(row);
      if (o.total_cost !== "" || o.quantity) body.options = [o];
      const p = await api("/api/parts", { method: "POST", body });
      partEditing = p.id; msg.textContent = "Created."; await openPartEditor(p.id);
    }
    loadPartList();
  } catch (e) { msg.textContent = e.message; }
}

/* ---- part slots on a product (called from the product drawer) ---- */
async function productPartSlots(productId, container) {
  const [d, parts] = await Promise.all([api(`/api/products/${productId}/part-slots`), api("/api/parts").then((r) => r.items)]);
  const again = () => productPartSlots(productId, container);
  const act = async (fn) => { try { await fn(); await again(); } catch (e) { container.querySelector(".slot-msg").textContent = e.message; } };
  container.innerHTML = `<h2>Parts this product uses</h2>
    ${d.slots.length ? d.slots.map((s) => `<div class="panel" style="margin:6px 0"><b>${esc(s.name)}</b> x${s.quantity}
      <button class="ghost" data-sdel="${s.slot_id}">Remove slot</button>
      <div>${s.parts.length ? s.parts.map((p) => `<span class="tag ${s.priced_by === p.name ? "ok" : ""}" title="${esc(p.note || "")}">${esc(p.name)}: ${
        p.unit_cost === null ? "no cost" : esc(trimCost(p.unit_cost))} <a href="#" data-prm="${s.slot_id}:${p.part_id}" title="Remove from this slot">x</a></span>`).join(" ")
        : '<span class="muted">No parts yet.</span>'}</div>
      <div class="muted">${s.cost === null ? "Cost unknown: " + esc(s.missing.join("; ")) : `Slot cost ${esc(trimCost(s.cost))} (the dearest part, ${esc(s.priced_by)}, x ${s.quantity})`}</div>
      <div class="toolbar"><select data-padd="${s.slot_id}"><option value="">add a part...</option>${parts.filter((p) => !s.parts.some((x) => x.part_id === p.id)).map((p) =>
        `<option value="${p.id}">${esc(p.name)}</option>`).join("")}</select>
        <input data-sqty="${s.slot_id}" type="number" min="1" value="${s.quantity}" style="width:60px" title="how many one product uses"><button data-sqsave="${s.slot_id}">Set quantity</button></div></div>`).join("")
      : '<div class="muted">No part slots. Add one (e.g. "Keyswitch") if this product needs a bought-in part.</div>'}
    ${d.has_slots ? `<div><b>Parts cost per product: ${d.total === null ? "unknown" : esc(trimCost(d.total))}</b></div>` : ""}
    <div class="toolbar"><input id="ns-name" placeholder="New slot name, e.g. Keyswitch" size="26"><input id="ns-qty" type="number" min="1" value="1" style="width:60px">
      <button id="ns-add">Add slot</button><span class="slot-msg muted"></span></div>`;
  container.querySelector("#ns-add").onclick = () => act(() => api(`/api/products/${productId}/part-slots`, { method: "POST",
    body: { name: container.querySelector("#ns-name").value.trim(), quantity: Number(container.querySelector("#ns-qty").value || 1) } }));
  container.querySelectorAll("[data-sdel]").forEach((b) => b.onclick = () => act(() => api(`/api/part-slots/${b.dataset.sdel}`, { method: "DELETE" })));
  container.querySelectorAll("[data-padd]").forEach((s) => s.onchange = () => s.value && act(() => api(`/api/part-slots/${s.dataset.padd}/parts`, { method: "POST", body: { part_id: Number(s.value) } })));
  container.querySelectorAll("[data-prm]").forEach((a) => a.onclick = (ev) => { ev.preventDefault(); const [sid, pid] = a.dataset.prm.split(":");
    act(() => api(`/api/part-slots/${sid}/parts/${pid}`, { method: "DELETE" })); });
  container.querySelectorAll("[data-sqsave]").forEach((b) => b.onclick = () => act(() => api(`/api/part-slots/${b.dataset.sqsave}`, { method: "PUT",
    body: { quantity: Number(container.querySelector(`[data-sqty="${b.dataset.sqsave}"]`).value) } })));
}
