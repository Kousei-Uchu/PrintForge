"use strict";

const matchState = { tier: "any", q: "", path: "", page: 1 };
const REL_TYPES = ["primary_model", "additional_component", "variant_model", "shared_model", "reference_asset"];
const FLAG_LABELS = { no_local_model: "No local model", externally_manufactured: "Made externally", excluded: "Excluded" };
const MATCH_LABELS = { confirmed: "File linked", review: "Check suggestion", low_confidence: "Weak suggestion", unmatched: "No file found",
  not_evaluated: "Not checked yet", no_local_model: "No file on this PC", externally_manufactured: "Made elsewhere", excluded: "Ignored" };

function matchTag(status) {
  const cls = status === "confirmed" ? "ok" : ["review", "low_confidence"].includes(status) ? "warn" : status === "unmatched" ? "bad" : "";
  return `<span class="tag ${cls}">${esc(MATCH_LABELS[status] || status)}</span>`;
}

function relSelect(id, current) {
  return `<select id="${id}">${REL_TYPES.map((r) => `<option ${r === current ? "selected" : ""} value="${r}">${r.replace("_", " ")}</option>`).join("")}</select>`;
}

function explanationHtml(expl) {
  if (!expl) return "";
  return `<table class="expl"><tbody>${(expl.signals || []).map((s) =>
    `<tr><td>${esc(s.signal.replace(/_/g, " "))}</td><td class="mono">${s.points}/${s.max}</td><td class="muted">${esc(s.detail)}</td></tr>`).join("")}</tbody></table>
    ${(expl.duplicate_asset_ids || []).length ? `<div class="muted">Identical content exists in ${expl.duplicate_asset_ids.length} other place(s).</div>` : ""}`;
}

async function renderMatching(view) {
  const st = await api("/api/matching/stats");
  const by = st.by_match_status;
  const card = (k) => `<div class="card"><div class="n">${by[k] || 0}</div><div class="l">${esc(MATCH_LABELS[k])}</div></div>`;
  view.innerHTML = `
    <div class="panel"><div class="toolbar">
      <button class="primary" id="m-run">Find matches for my products</button>
      <label><input type="checkbox" id="m-inc"> Include products that already have a confirmed model</label>
      <span class="muted">Forge compares each product's name with your file names and scores every guess out of 100. Nothing is linked until you confirm it${st.auto_confirm_enabled ? " (automatic confirming is ON)" : ""}.</span>
    </div><div id="m-status" class="muted"></div></div>
    <div class="panel" id="m-vision"></div>
    <div class="cards">${["review", "low_confidence", "confirmed", "unmatched", "not_evaluated"].map(card).join("")}</div>
    <details class="more"><summary>Other statuses</summary><div class="cards">${["no_local_model", "externally_manufactured", "excluded"].map(card).join("")}</div></details>
    <div class="toolbar">
      ${["any", "high", "review", "low"].map((t) => `<button class="${matchState.tier === t ? "primary" : ""}" data-tier="${t}">${t === "any" ? "All suggestions" : t[0].toUpperCase() + t.slice(1)}</button>`).join("")}
      <input id="m-q" placeholder="Filter by product title" value="${esc(matchState.q)}">
      <input id="m-path" size="34" placeholder="Filter by file path or folder" title="Only suggestions whose file path contains this text. Capitals and / or \\ do not matter." value="${esc(matchState.path)}">
    </div>
    <div id="m-queue"></div>`;
  document.getElementById("m-run").onclick = async (e) => {
    e.target.disabled = true;
    document.getElementById("m-status").textContent = "Matching…";
    try {
      const r = await api("/api/matching/suggest", { method: "POST", body: { include_confirmed: document.getElementById("m-inc").checked } });
      document.getElementById("m-status").innerHTML = `Evaluated ${r.products_evaluated} products against ${r.assets_indexed} files: ${r.high} high, ${r.review} review, ${r.low} low; ${r.no_candidates} without candidates; ${r.skipped_confirmed} already confirmed; ${r.skipped_flagged} flagged.`;
      await renderMatching(view);
    } catch (err) { document.getElementById("m-status").innerHTML = `<span class="tag bad">${esc(err.message)}</span>`; e.target.disabled = false; }
  };
  view.querySelectorAll("[data-tier]").forEach((b) => b.onclick = () => { matchState.tier = b.dataset.tier; matchState.page = 1; renderMatching(view); });
  let t; document.getElementById("m-q").oninput = (e) => { clearTimeout(t); t = setTimeout(() => { matchState.q = e.target.value; matchState.page = 1; loadQueue(); }, 250); };
  let tp; document.getElementById("m-path").oninput = (e) => { clearTimeout(tp); tp = setTimeout(() => { matchState.path = e.target.value; matchState.page = 1; loadQueue(); }, 250); };
  await loadVision();
  await loadQueue();
}

const WEIGHT_LABELS = { exact_sku: "Exact SKU", existing_confirmed: "Confirmed link", product_identifier: "Product ID in name", exact_title: "Exact title",
  filename_similarity: "Filename", folder_similarity: "Folder", tag_similarity: "Tags", description_similarity: "Description",
  ai_semantic: "Vision verdict", image_caption: "Render caption", weight_consistency: "Weight" };

async function loadVision() {
  const box = document.getElementById("m-vision");
  if (!box) return;
  const v = await api("/api/matching/vision/status").catch((e) => ({ error: e.message }));
  if (v.error) { box.innerHTML = `<span class="tag bad">${esc(v.error)}</span>`; return; }
  box.innerHTML = `
    <details><summary><strong>Visual matching</strong> ${v.ready ? `<span class="tag ok">ready · ${esc(v.model)}</span>` : `<span class="tag warn">not ready</span>`}
      <span class="muted">${v.thumbnails.ok} thumbnails · ${v.asset_captions} captioned files · ${v.product_captions} product photos described · ${v.verdicts.yes + v.verdicts.no + v.verdicts.unsure} comparisons</span></summary>
      ${v.problems.map((p) => `<div class="tag warn">${esc(p)}</div>`).join("")}
      <p class="muted">Finds files whose names say nothing: Forge draws each model, a local vision model describes it, then compares it with the product photo.
        It only adds suggestions to review; nothing is confirmed automatically. Product photos are downloaded only from ${v.image_allowed_hosts.map(esc).join(", ")}.
        Thumbnails exist only for STL, OBJ and 3MF.</p>
      <div class="toolbar">
        <label>Files to caption per run <input id="vm-limit" type="number" min="1" value="300" style="width:80px"></label>
        <label>Only under folder <input id="vm-folder" placeholder="(optional path prefix)" style="width:220px"></label>
        <label><input type="checkbox" id="vm-verify" checked> Compare with product photos</label>
        <button class="primary" id="vm-run" ${v.ready ? "" : "disabled"}>Run visual matching</button><span id="vm-msg" class="muted"></span>
      </div>
      <details><summary>Scoring weights (points each signal can add; the total is capped at 100)</summary>
        <div class="toolbar" style="flex-wrap:wrap">${Object.entries(v.weights).map(([k, w]) => `<label>${esc(WEIGHT_LABELS[k] || k)} <input data-w="${k}" type="number" min="0" step="1" value="${w}" style="width:64px"></label>`).join("")}
          <button id="vm-save-w">Save weights</button><button class="ghost" id="vm-reset-w">Reset to defaults</button><span id="vm-wmsg" class="muted"></span></div>
        <p class="muted">Changing weights only changes future “Find matches” runs. Vision and weight signals never confirm a match by themselves.</p>
      </details>
    </details>`;
  const run = document.getElementById("vm-run");
  run.onclick = async () => {
    const input = { verify: document.getElementById("vm-verify").checked, asset_limit: Number(document.getElementById("vm-limit").value) || null };
    const folder = document.getElementById("vm-folder").value.trim();
    if (folder) input.folder_prefix = folder;
    try {
      const j = await api("/api/jobs", { method: "POST", body: { task_type: "vision_match", input } });
      document.getElementById("vm-msg").innerHTML = `Started job #${j.id}; follow it on the Jobs page. Re-run “Find matches” when it finishes.`;
    } catch (e) { document.getElementById("vm-msg").innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; }
  };
  document.getElementById("vm-save-w").onclick = async () => {
    const weights = {}; box.querySelectorAll("[data-w]").forEach((i) => weights[i.dataset.w] = Number(i.value));
    try { await api("/api/settings/matching", { method: "PUT", body: { values: { weights } } }); document.getElementById("vm-wmsg").textContent = "Saved."; }
    catch (e) { document.getElementById("vm-wmsg").innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; }
  };
  document.getElementById("vm-reset-w").onclick = async () => {
    try { await api("/api/settings/matching", { method: "DELETE" }); await loadVision(); } catch (e) { alert(e.message); }
  };
}

async function loadQueue() {
  const box = document.getElementById("m-queue");
  if (!box) return;
  const p = new URLSearchParams({ tier: matchState.tier, page: matchState.page, page_size: 10 });
  if (matchState.q) p.set("q", matchState.q);
  if (matchState.path.trim()) p.set("path", matchState.path.trim());
  const data = await api("/api/matching?" + p).catch((e) => ({ error: e.message }));
  if (data.error) { box.innerHTML = `<div class="empty">${esc(data.error)}</div>`; return; }
  if (!data.items.length) { box.innerHTML = `<div class="empty">${matchState.path.trim() ? "No suggestions have a file under that path." : "Nothing to review here. Sync products, scan files, then press “Find matches”."}</div>`; return; }
  const pages = Math.max(1, Math.ceil(data.total / data.page_size));
  box.innerHTML = data.items.map((it) => `
    <div class="panel" data-product="${it.product.id}">
      <div class="toolbar" style="justify-content:space-between">
        <div><strong>${esc(it.product.title)}</strong> <span class="muted">${esc(it.product.vendor || "")}</span>
          <div class="mono muted">${it.product.skus.map(esc).join(", ") || "no SKU"}</div></div>
        <img class="thumb" loading="lazy" alt="product photo" src="/api/matching/products/${it.product.id}/image" onerror="this.remove()">
        <div class="toolbar">${Object.entries(FLAG_LABELS).map(([f, l]) => `<button class="ghost" data-flag="${f}" title="Mark this product">${l}</button>`).join("")}
          <button class="ghost" data-open="${it.product.id}">Details</button></div>
      </div>
      ${it.candidates.map((c) => `
        <div class="cand" data-link="${c.id}">
          <div class="toolbar" style="justify-content:space-between">
            <img class="thumb" loading="lazy" alt="render of the model" src="/api/matching/assets/${c.asset.id}/thumbnail" onerror="this.remove()">
            <div><span class="tag ${c.tier === "high" ? "ok" : c.tier === "review" ? "warn" : ""}">${c.score}</span>
              <strong>${esc(c.asset.filename)}</strong>
              <span class="muted">${humanSize(c.asset.file_size)}${c.asset.dimensions ? " · " + c.asset.dimensions.map((d) => d.toFixed(1)).join(" × ") + (c.asset.units === "unknown" ? " (units ?)" : "") : ""}${c.asset.triangle_count ? " · " + c.asset.triangle_count + " tris" : ""}</span>
              ${c.variant_id ? `<span class="tag">variant-specific</span>` : ""}
              ${c.also_linked_to.length ? `<span class="tag warn" title="${esc(c.also_linked_to.join(", "))}">also linked to ${c.also_linked_to.length}</span>` : ""}
              <div class="path muted">${esc(c.asset.virtual_path)}</div></div>
            <div class="toolbar">${relSelect("rel-" + c.id, "primary_model")}
              <button class="primary" data-confirm="${c.id}">Confirm</button><button data-reject="${c.id}">Reject</button>
              <button class="ghost" data-why="${c.id}">Why?</button></div>
          </div>
          <div class="why" id="why-${c.id}" hidden>${explanationHtml(c.explanation)}</div>
        </div>`).join("")}
    </div>`).join("") + `<div class="pager"><button id="mq-prev" ${data.page <= 1 ? "disabled" : ""}>Prev</button>
      <span>Page ${data.page} of ${pages} · ${data.total} products</span><button id="mq-next" ${data.page >= pages ? "disabled" : ""}>Next</button></div>`;
  const act = async (fn) => { try { await fn(); await renderMatching(document.getElementById("view")); } catch (e) { alert(e.message); } };
  box.querySelectorAll("[data-confirm]").forEach((b) => b.onclick = () => act(() => api(`/api/matching/${b.dataset.confirm}/confirm`, { method: "POST", body: { relationship_type: document.getElementById("rel-" + b.dataset.confirm).value } })));
  box.querySelectorAll("[data-reject]").forEach((b) => b.onclick = () => act(() => api(`/api/matching/${b.dataset.reject}/reject`, { method: "POST" })));
  box.querySelectorAll("[data-why]").forEach((b) => b.onclick = () => { const el = document.getElementById("why-" + b.dataset.why); el.hidden = !el.hidden; });
  box.querySelectorAll("[data-flag]").forEach((b) => b.onclick = () => act(() => api(`/api/matching/products/${b.closest("[data-product]").dataset.product}/flag`, { method: "PUT", body: { flag: b.dataset.flag } })));
  box.querySelectorAll("[data-open]").forEach((b) => b.onclick = () => openProduct(b.dataset.open));
  document.getElementById("mq-prev").onclick = () => { matchState.page--; loadQueue(); };
  document.getElementById("mq-next").onclick = () => { matchState.page++; loadQueue(); };
}

/** Manual linking + flags, shown inside the product drawer. */
async function productLinkTools(productId, container, onChange) {
  const d = await api(`/api/matching/products/${productId}`);
  const live = d.links.filter((l) => l.status !== "rejected");
  container.innerHTML = `
    <h2>Model files ${matchTag(d.match_status)} <a class="btn-link" href="#assisted/${Number(productId)}" title="Open this product in Assisted mode">Slice this product &rarr;</a></h2>
    ${live.length ? `<table><tbody>${live.map((l) => `<tr><td>${esc(l.asset.filename)}<div class="path muted">${esc(l.asset.virtual_path)}</div></td>
      <td>${l.status === "confirmed" ? '<span class="tag ok">confirmed</span>' : `<span class="tag">${l.score}</span>`}<div class="muted">${esc(l.relationship_type.replace("_", " "))}</div></td>
      <td>${l.status === "confirmed" ? `<button data-remove="${l.id}">Remove</button>` : `<button class="primary" data-confirm="${l.id}">Confirm</button> <button data-reject="${l.id}">Reject</button>`}</td></tr>`).join("")}</tbody></table>`
      : '<div class="muted">No linked or suggested files.</div>'}
    <div class="toolbar" style="margin-top:8px"><input id="pl-q" type="search" placeholder="Find a file to link (name or path)" size="28">${relSelect("pl-rel", "primary_model")}
      <button class="ghost" id="pl-native" title="Opens this computer's file dialog">Choose a file...</button></div>
    <div class="muted" id="pl-msg"></div><div id="pl-results"></div>
    <div class="toolbar" style="margin-top:8px"><span class="muted">Mark as:</span>${Object.entries(FLAG_LABELS).map(([f, l]) =>
      `<button class="${d.flag === f ? "primary" : "ghost"}" data-flag="${f}">${l}</button>`).join("")}${d.flag ? '<button data-unflag="1">Clear</button>' : ""}</div>`;
  const run = async (fn) => { try { await fn(); await productLinkTools(productId, container, onChange); onChange && onChange(); } catch (e) { const m = document.getElementById("pl-msg"); if (m) m.innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; } };
  container.querySelectorAll("[data-confirm]").forEach((b) => b.onclick = () => run(() => api(`/api/matching/${b.dataset.confirm}/confirm`, { method: "POST", body: {} })));
  container.querySelectorAll("[data-reject]").forEach((b) => b.onclick = () => run(() => api(`/api/matching/${b.dataset.reject}/reject`, { method: "POST" })));
  container.querySelectorAll("[data-remove]").forEach((b) => b.onclick = () => run(() => api(`/api/matching/${b.dataset.remove}/remove`, { method: "POST" })));
  container.querySelectorAll("[data-flag]").forEach((b) => b.onclick = () => run(() => api(`/api/matching/products/${productId}/flag`, { method: "PUT", body: { flag: b.dataset.flag } })));
  container.querySelectorAll("[data-unflag]").forEach((b) => b.onclick = () => run(() => api(`/api/matching/products/${productId}/flag`, { method: "DELETE" })));
  const link = (assetId) => run(() => api("/api/matching/link", { method: "POST", body: { product_id: Number(productId), asset_id: Number(assetId), relationship_type: document.getElementById("pl-rel").value } }));
  const search = async () => {
    const q = document.getElementById("pl-q").value.trim();
    if (q.length < 2) { document.getElementById("pl-results").innerHTML = ""; return; }
    const r = await api("/api/assets?" + new URLSearchParams({ q, page_size: 12, availability: "available" }));
    document.getElementById("pl-results").innerHTML = r.items.length ? `<table><tbody>${r.items.map((a) => `<tr><td>${assetThumb(a)}${esc(a.filename)}<div class="path muted">${esc(a.virtual_path)}</div></td>
      <td><button data-link-asset="${a.id}">Link</button></td></tr>`).join("")}</tbody></table>` : '<div class="muted">No files found.</div>';
    document.querySelectorAll("[data-link-asset]").forEach((b) => b.onclick = () => link(b.dataset.linkAsset));
  };
  let st; document.getElementById("pl-q").addEventListener("input", () => { clearTimeout(st); st = setTimeout(search, 250); });
  document.getElementById("pl-native").onclick = async () => {
    const m = document.getElementById("pl-msg");
    const id = await affPickNative((t) => { m.textContent = t || ""; });
    if (id) link(id);
  };
}
