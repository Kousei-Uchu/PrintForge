"use strict";

const productState = { collection: "", q: "", status: "", missing_sku: false, sort: "title", order: "asc", page: 1, page_size: 50 };
let syncPoll = null;

function money(v, cur) { return v === null || v === undefined ? "-" : `${esc(v)} ${esc(cur || "")}`.trim(); }

async function renderProducts(view) {
  const [stats, conn] = await Promise.all([api("/api/products/stats"), api("/api/shopify/status")]);
  const opt = (obj, cur) => `<option value="">All</option>` + Object.keys(obj).map((k) => `<option ${k === cur ? "selected" : ""}>${esc(k)}</option>`).join("");
  view.innerHTML = `
    <div class="panel" id="sync-panel">
      ${conn.token_configured && conn.shop
        ? `<div class="toolbar" style="margin:0"><span><span class="dot ok"></span> Connected to <b>${esc(conn.shop)}</b></span><span class="spacer"></span>
            <button class="primary" id="sh-sync">Update products from Shopify</button><button class="ghost" id="sh-cancel" hidden>Cancel</button></div>`
        : `<div class="banner warn" style="margin:0 0 12px"><b class="bt">Shopify isn't connected yet.</b>Add your shop address and access token to the <code>shopify</code> section of config.yaml, restart Forge, then press Test connection.</div>
           <div class="toolbar" style="margin:0"><button class="primary" id="sh-sync">Update products from Shopify</button><button class="ghost" id="sh-cancel" hidden>Cancel</button></div>`}
      <div id="sync-status" class="help"></div>
      <details class="more"><summary>More sync options</summary>
        <div class="toolbar"><button id="sh-validate">Test connection</button><label><input type="checkbox" id="sh-full"> Re-download everything (slower; use if collections look out of date)</label></div>
        <div class="help">Forge only reads from Shopify unless you turn write-back on below. ${conn.write_back_enabled ? "Write-back is allowed by your config." : "Write-back is off."}</div></details>
    </div>
    <div class="panel" id="wb-panel"></div>
    <div class="help" style="margin:-6px 0 14px">${stats.total_products.toLocaleString()} products${stats.variants_without_sku ? ` · ${stats.variants_without_sku} without a SKU (tick “Missing SKU” to see them)` : ""}${stats.duplicate_skus ? ` · <span class="tag warn">${stats.duplicate_skus} duplicated SKU(s)</span>` : ""}</div>
    <div class="toolbar">
      <input id="p-q" type="search" placeholder="Search by name, SKU, tag or collection" size="36" value="${esc(productState.q)}">
      <select id="p-status" title="Show products by Shopify status">${opt(stats.by_status, productState.status.toUpperCase()).replace(">All<", ">Any status<")}</select>
      <select id="p-coll" title="Shopify collection"><option value="">Any collection</option></select>
      <label><input type="checkbox" id="p-nosku" ${productState.missing_sku ? "checked" : ""}> Missing SKU</label>
    </div>
    <div id="product-table"></div>`;
  let t; document.getElementById("p-q").addEventListener("input", (e) => {
    clearTimeout(t); t = setTimeout(() => { productState.q = e.target.value; productState.page = 1; loadProductTable(); }, 250); });
  document.getElementById("p-status").addEventListener("change", (e) => { productState.status = e.target.value; productState.page = 1; loadProductTable(); });
  api("/api/products/facets").then((f) => {
    const sel = document.getElementById("p-coll"); if (!sel) return;
    sel.innerHTML = f.collections_synced ? '<option value="">Any collection</option>' + f.collection.map((c) => `<option value="${esc(c.value)}">${esc(c.label)} (${c.count})</option>`).join("")
      : '<option value="">Collections: run a full sync</option>';
    sel.value = productState.collection;
  }).catch(() => {});
  document.getElementById("p-coll").addEventListener("change", (e) => { productState.collection = e.target.value; productState.page = 1; loadProductTable(); });
  document.getElementById("p-nosku").addEventListener("change", (e) => { productState.missing_sku = e.target.checked; productState.page = 1; loadProductTable(); });
  document.getElementById("sh-sync").addEventListener("click", startSync);
  document.getElementById("sh-cancel").addEventListener("click", cancelSync);
  document.getElementById("sh-validate").addEventListener("click", async (e) => {
    e.target.disabled = true;
    const r = await api("/api/shopify/validate", { method: "POST" }).catch((err) => ({ ok: false, error: err.message }));
    document.getElementById("sync-status").innerHTML = r.ok
      ? `<span class="tag ok">Connected</span> ${esc(r.shop)} (${esc(r.domain)}), currency ${esc(r.currency)}`
      : `<span class="tag bad">${esc(r.error)}</span>`;
    e.target.disabled = false;
  });
  renderWriteback();
  await loadProductTable();
  pollSync(true);
}

async function loadProductTable() {
  const box = document.getElementById("product-table");
  if (!box) return;
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(productState)) if (v !== "" && v !== false) p.set(k, v);
  let data;
  try { data = await api("/api/products?" + p); } catch (e) { box.innerHTML = `<div class="empty">${esc(e.message)}</div>`; return; }
  if (!data.items.length) { box.innerHTML = `<div class="empty">No products yet. Connect Shopify (see the box above), then press “Update products from Shopify”.</div>`; return; }
  const th = (key, label) => `<th class="sortable" data-sort="${key}">${label}${productState.sort === key ? (productState.order === "asc" ? " ▲" : " ▼") : ""}</th>`;
  const pages = Math.max(1, Math.ceil(data.total / data.page_size));
  box.innerHTML = `<table><thead><tr><th></th>${th("title", "Title")}${th("status", "Status")}<th>SKUs</th><th>Variants</th>
      <th>Price</th><th>3D file</th></tr></thead><tbody>
    ${data.items.map((i) => `<tr class="row" tabindex="0" data-id="${i.id}">
      <td>${i.image_url ? `<img src="${esc(i.image_url)}" alt="" width="36" height="36" style="object-fit:cover;border-radius:4px" loading="lazy" referrerpolicy="no-referrer">` : ""}</td>
      <td>${esc(i.title)}<div class="muted">${esc(i.vendor || "")}</div>${(i.collections || []).map((c) => `<span class="tag">${esc(c.title)}</span>`).join(" ")}</td>
      <td><span class="tag">${esc(i.status)}</span></td>
      <td class="mono">${i.skus.slice(0, 2).map(esc).join(", ")}${i.skus.length > 2 ? ` +${i.skus.length - 2}` : ""}${i.missing_sku_count ? ` <span class="tag warn">${i.missing_sku_count} no SKU</span>` : ""}</td>
      <td>${i.variant_count}</td>
      <td>${i.price_min === i.price_max ? money(i.price_min, i.currency) : `${esc(i.price_min)}–${money(i.price_max, i.currency)}`}</td>
      <td>${matchTag(i.match_status)}</td></tr>`).join("")}
    </tbody></table>
    <div class="pager"><button id="pp-prev" ${data.page <= 1 ? "disabled" : ""}>Prev</button>
      <span>Page ${data.page} of ${pages} · ${data.total.toLocaleString()} products</span>
      <button id="pp-next" ${data.page >= pages ? "disabled" : ""}>Next</button></div>`;
  box.querySelectorAll("th.sortable").forEach((el) => el.addEventListener("click", () => {
    const k = el.dataset.sort; productState.order = productState.sort === k && productState.order === "asc" ? "desc" : "asc";
    productState.sort = k; loadProductTable(); }));
  box.querySelectorAll("tr.row").forEach((el) => el.addEventListener("click", () => openProduct(el.dataset.id)));
  document.getElementById("pp-prev").onclick = () => { productState.page--; loadProductTable(); };
  document.getElementById("pp-next").onclick = () => { productState.page++; loadProductTable(); };
}

async function openProduct(id) {
  const p = await api(`/api/products/${id}`);
  document.getElementById("drawer-title").textContent = p.title;
  document.getElementById("drawer-body").innerHTML = `
    <dl class="kv"><dt>Shopify ID</dt><dd class="mono">${esc(p.shopify_gid)}</dd><dt>Handle</dt><dd>${esc(p.handle)}</dd>
      <dt>Status</dt><dd>${esc(p.status)}${p.remote_state === "missing" ? ' <span class="tag bad">no longer in Shopify</span>' : ""}</dd>
      <dt>Vendor / type</dt><dd>${esc([p.vendor, p.product_type].filter(Boolean).join(" / ") || "-")}</dd><dt>Collections</dt><dd>${(p.collections || []).map((c) => `<span class="tag">${esc(c.title)}</span>`).join(" ") || "-"}</dd><dt>Tags</dt><dd>${p.tags.map((t) => `<span class="tag">${esc(t)}</span>`).join(" ")}</dd>
      <dt>Updated in Shopify</dt><dd>${fmtDate(p.shopify_updated_at)}</dd><dt>Last synced</dt><dd>${fmtDate(p.last_synced_at)}</dd></dl>
    <h2>Description</h2><p>${esc(p.description)}</p>
    <div id="drawer-links"></div>
    <div id="drawer-parts"></div>
    <h2>Variants</h2><table><thead><tr><th>Title</th><th>SKU</th><th>Price</th><th>Options</th></tr></thead><tbody>
    ${p.variants.map((v) => `<tr><td>${esc(v.title)}${v.remote_state === "missing" ? ' <span class="tag bad">removed</span>' : ""}</td>
      <td class="mono">${esc(v.sku || "—")}</td><td>${money(v.price, v.currency)}</td>
      <td>${(v.options || []).map((o) => `${esc(o.name)}: ${esc(o.value)}`).join(", ")}</td></tr>`).join("")}</tbody></table>`;
  document.getElementById("drawer").hidden = false;
  productLinkTools(id, document.getElementById("drawer-links"), loadProductTable);
  productPartSlots(id, document.getElementById("drawer-parts")).catch((e) => { document.getElementById("drawer-parts").innerHTML = `<div class="muted">${esc(e.message)}</div>`; });
}

async function startSync() {
  try {
    await api("/api/products/sync", { method: "POST", body: { full: document.getElementById("sh-full").checked } });
    pollSync(true);
  } catch (e) { document.getElementById("sync-status").innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; }
}

async function cancelSync() {
  const { items } = await api("/api/products/sync/runs?limit=1");
  if (items[0]) await api(`/api/products/sync/runs/${items[0].id}/cancel`, { method: "POST" }).catch(() => {});
}

async function pollSync(initial = false) {
  clearTimeout(syncPoll);
  const panel = document.getElementById("sync-status");
  if (!panel) return;
  let items;
  try { ({ items } = await api("/api/products/sync/runs?limit=1")); } catch (_) { return; }
  const run = items[0];
  const active = run && (run.status === "running" || run.status === "queued");
  document.getElementById("sh-sync").disabled = !!active;
  document.getElementById("sh-cancel").hidden = !active;
  if (run && (active || !initial || run.status !== "completed")) {
    const st = run.stats || {};
    panel.innerHTML = (active ? '<div class="progress"><i></i></div>' : "") +
      `<div>${statusTag(run.status)} <span class="muted">#${run.id} · ${esc(run.mode)} · ${fmtDate(run.started_at)}</span></div>
       <div class="muted">${st.products_seen ?? 0} products · ${st.products_new ?? 0} new · ${st.products_updated ?? 0} changed ·
       ${st.variants_seen ?? 0} variants · ${st.requests ?? 0} requests · ${st.retries ?? 0} retries
       ${st.current_status ? "· " + esc(st.current_status) : ""}</div>${run.error ? `<div class="tag bad">${esc(run.error)}</div>` : ""}`;
  }
  if (active) syncPoll = setTimeout(() => { pollSync(); loadProductTable(); }, 1500);
  else if (!initial) loadProductTable();
}
