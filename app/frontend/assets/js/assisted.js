"use strict";
/* Assisted mode wizard (step-by-step). Blender is the preview/interaction surface.
   Steps: pick product -> find file -> select objects in Blender -> (next steps).
   No extra controls; the agent assists the current task. */

const asst = { step: "pick", product: null, model: null, scene: null, asset: null, selected: new Map(), plate: null, viewer: null, filaments: [], previewVariant: null, blenderLive: true, statusFilter: "all", q: "" };

let _asstPreviewTimer = null;
function asstPreviewStatus(state) {
  const el = document.getElementById("as-blend-status");
  if (!el) return;
  if (state === "live") el.innerHTML = '<span class="tag ok">Sent to Blender</span>';
  else if (state === "error") el.innerHTML = '<span class="tag warn">Could not reach Forge</span>';
  else if (state === "off") el.innerHTML = '<span class="muted">paused</span>';
  else el.innerHTML = "";
}
function asstPublishPreview() {
  clearTimeout(_asstPreviewTimer);
  if (!asst.blenderLive) return;
  _asstPreviewTimer = setTimeout(async () => {
    if (!window.asst || !asst.scene || !asst.asset || !asst.blenderLive) return;
    try {
      const sc = asst.scene;
      const plate = asst.plate;
      const ids = sc.objects
        .filter((o) => sc.instances.some((i) => i.object_id === o.object_id && (plate === null || i.plate === plate)))
        .map((o) => o.object_id);
      const colours = {};
      if (asst.viewer && asst.viewer.colours) for (const [k, v] of asst.viewer.colours.entries()) colours[String(k)] = v;
      const palette = {};
      const pal = (asst.viewer && asst.viewer.palette) || [];
      for (let n = 0; n < pal.length; n++) {
        const rgb = pal[n];
        if (rgb) palette[String(n)] = '#' + rgb.map((x) => Math.round(x * 255).toString(16).padStart(2, '0')).join('');
      }
      await api('/api/assisted/preview', { method: 'POST', body: {
        asset_id: asst.asset.asset_id,
        product_id: asst.product ? asst.product.id : null,
        plate,
        selected: [...(asst.selected ? asst.selected.keys() : [])].flatMap((i) => (typeof asstGroupOf === 'function' ? asstGroupOf(i).object_ids : [i])),
        colours, palette, object_ids: ids,
        scene: { asset: sc.asset, objects: sc.objects, instances: sc.instances, plates: sc.plates, grouping: sc.grouping, project: sc.project || null }
      }});
      asstPreviewStatus('live');
    } catch (e) {
      asstPreviewStatus('error');
    }
  }, 250);
}

function asstSetStep(step) {
  clearTimeout(_asstSelPoll);
  asst.step = step;
  asstRender();
}

function asstRender() {
  const view = document.getElementById("view");
  if (!view) return;
  const steps = [
    { id: "pick", n: 1, label: "Pick product" },
    { id: "file", n: 2, label: "Find file" },
    { id: "blender-select", n: 3, label: "Select objects" },
    { id: "joints", n: 4, label: "Joints" },
    { id: "colours", n: 5, label: "Colours" },
    { id: "slice", n: 6, label: "Slice" },
    { id: "render", n: 7, label: "Render" },
    { id: "done", n: 8, label: "Done" },
  ];
  const cur = steps.find((s) => s.id === asst.step) || steps[0];
  view.innerHTML = `
    <div class="as-prog">${steps.map((s) => `<div class="as-pstep ${s.id === cur.id ? "on" : ""} ${steps.indexOf(s) < steps.indexOf(cur) ? "done" : ""}"><span class="n">${s.n}</span><span>${esc(s.label)}</span></div>`).join("")}</div>
    <div class="panel" id="as-step"></div>`;
  if (asst.step === "pick") asstStepPick();
  else if (asst.step === "file") asstStepFile();
  else if (asst.step === "blender-select") asstStepBlenderSelect();
  else if (asst.step === "joints") asstStepJoints();
  else if (asst.step === "colours") asstStepColours();
  else if (asst.step === "slice") asstStepSlice();
  else if (asst.step === "render") asstStepRender();
  else asstStepDone();
}

async function renderAssisted(view, arg) {
  clearTimeout(_asstSelPoll);
  // reset transient state but keep filter
  Object.assign(asst, { product: null, model: null, scene: null, asset: null, selected: new Map(), plate: null, viewer: null, previewVariant: null, step: "pick" });
  asstRender();
  if (arg && Number(arg)) {
    try { const p = await api(`/api/products/${Number(arg)}`); await asstChooseProduct(p.id, p.title); return; } catch (_) { /* fall through */ }
  }
  asstFindProducts();
}

async function asstFindProducts() {
  const box = document.getElementById("as-step");
  const q = (document.getElementById("as-q") ? document.getElementById("as-q").value.trim() : asst.q) || "";
  asst.q = q;
  const status = (document.getElementById("as-status") ? document.getElementById("as-status").value : asst.statusFilter) || "all";
  asst.statusFilter = status;
  const params = new URLSearchParams({ page_size: "40" });
  if (q) params.set("q", q);
  if (status && status !== "all") params.set("match_status", status);
  const { items } = await api(`/api/products?${params.toString()}`);
  const list = document.getElementById("as-plist");
  if (!list) return;
  list.innerHTML = items.length ? `<div class="as-list">${items.map((p) => `<div class="as-item cand" tabindex="0" data-ap="${p.id}" data-t="${esc(p.title)}">
      ${p.image_url ? `<img class="thumb" loading="lazy" decoding="async" alt="" src="${esc(p.image_url)}" referrerpolicy="no-referrer" onerror="this.remove()">` : ""}
      <div class="body"><div class="title">${esc(p.title)}</div><div class="sub">${esc(p.vendor || "")} ${p.match_status ? `<span class="tag">${esc(p.match_status)}</span>` : ""}</div></div>
      <div class="side"><span class="muted">${p.variant_count || 0} variant(s)</span></div></div>`).join("")}</div>` : '<div class="muted">No products match.</div>';
  list.querySelectorAll("[data-ap]").forEach((r) => r.onclick = () => asstChooseProduct(Number(r.dataset.ap), r.dataset.t));
}

function asstStepPick() {
  const box = document.getElementById("as-step");
  box.innerHTML = `
    <h2>Pick a product</h2>
    <div class="as-actions">
      <input id="as-q" class="grow" type="search" placeholder="Search products by title, SKU, tag or collection" value="${esc(asst.q || "")}">
      <select id="as-status">
        <option value="all">All statuses</option>
        <option value="not_evaluated">Not evaluated</option>
        <option value="unmatched">Unmatched</option>
        <option value="needs_review">Needs review</option>
        <option value="matched">Matched</option>
        <option value="confirmed">Confirmed</option>
      </select>
    </div>
    <div id="as-plist"><div class="muted">Loading products...</div></div>`;
  const sel = document.getElementById("as-status"); sel.value = asst.statusFilter || "all";
  let t; document.getElementById("as-q").addEventListener("input", () => { clearTimeout(t); t = setTimeout(asstFindProducts, 250); });
  sel.onchange = asstFindProducts;
  asstFindProducts();
  document.getElementById("as-q").focus();
}

async function asstChooseProduct(id, title) {
  asst.product = { id, title };
  try { history.replaceState(null, "", "#assisted/" + id); sessionStorage.setItem("forge.asst.product", JSON.stringify({ id, title })); } catch (_) {}
  asst.step = "file";
  asstRender();
}

async function asstStepFile() {
  if (!asst.product) { asstSetStep("pick"); return; }
  const box = document.getElementById("as-step");
  box.innerHTML = `
    <div class="as-chosen"><div><div class="muted">Product</div><b>${esc(asst.product.title)}</b></div><span class="spacer"></span><button class="ghost" id="as-back">Change product</button></div>
    <h2>Find its file</h2>
    <div id="as-sugg" class="muted">Looking for files that match...</div>
    <div class="as-actions" style="margin-top:10px"><input id="as-aq" class="grow" type="search" placeholder="Search your library by file name"><button class="ghost" id="as-native">Browse this computer...</button></div>
    <div class="muted" id="as-fmsg"></div><div id="as-alist"></div>`;
  document.getElementById("as-back").onclick = () => { asst.product = null; asstSetStep("pick"); };
  asstStepFileLoad();
}

async function asstStepFileLoad() {
  if (!document.getElementById("as-sugg")) return;
  const { items } = await api(`/api/assisted/products/${asst.product.id}/suggestions`);
  const sg = document.getElementById("as-sugg");
  const usable = items.filter((a) => a.available && a.supported);
  const confirmed = usable.filter((a) => a.status === "confirmed");
  // If exactly one confirmed file, make it the obvious action but still show it.
  sg.className = "";
  sg.innerHTML = items.length ? `<div class="as-list">${items.map((a) => `<div class="as-item">${typeof assetThumb === "function" ? assetThumb({ id: a.asset_id, extension: a.filename.split(".").pop() }) : ""}
      <div class="body"><div class="title">${esc(a.filename)}</div><div class="sub mono">${esc(a.virtual_path || "")}</div></div>
      <div class="side">${a.status === "confirmed" ? '<span class="tag ok">linked</span>' : `<span class="tag">${a.score === null ? "?" : Math.round(a.score)} pts</span>`}
      <button class="${a.status === "confirmed" ? "primary" : ""}" data-ause="${a.asset_id}" data-astatus="${esc(a.status)}" ${a.available && a.supported ? "" : "disabled"}>Use this file</button></div></div>`).join("")}</div>`
    : `<div class="muted">No suggestions yet. <button id="as-find">Find matches for this product</button></div>`;
  const f = document.getElementById("as-find");
  if (f) f.onclick = async () => { f.disabled = true; try { await api("/api/matching/suggest", { method: "POST", body: { product_ids: [asst.product.id] } }); asstStepFileLoad(); } catch (e) { document.getElementById("as-fmsg").textContent = e.message; } };
  sg.querySelectorAll("[data-ause]").forEach((b) => b.onclick = () => asstUseFile(Number(b.dataset.ause), b.dataset.astatus));
  const run = async () => {
    const q = document.getElementById("as-aq").value.trim();
    if (!q) { document.getElementById("as-alist").innerHTML = ""; return; }
    const r = await api(`/api/assets?page_size=25&availability=available&q=${encodeURIComponent(q)}`);
    const ok = r.items.filter((a) => ["3mf", "stl", "obj"].includes(String(a.extension).replace(".", "").toLowerCase()));
    document.getElementById("as-alist").innerHTML = ok.length ? `<div class="as-list" style="margin-top:8px">${ok.map((a) => `<div class="as-item">${typeof assetThumb === "function" ? assetThumb(a) : ""}
      <div class="body"><div class="title">${esc(a.filename)}</div><div class="sub mono">${esc(a.virtual_path || "")}</div></div>
      <div class="side"><button data-ause2="${a.id}">Use this file</button></div></div>`).join("")}</div>` : '<div class="muted">No 3MF, STL or OBJ files match.</div>';
    document.querySelectorAll("[data-ause2]").forEach((b) => b.onclick = () => asstUseFile(Number(b.dataset.ause2), null));
  };
  let t; const aq = document.getElementById("as-aq"); if (aq) aq.addEventListener("input", () => { clearTimeout(t); t = setTimeout(run, 250); });
  const nb = document.getElementById("as-native"); if (nb) nb.onclick = async () => { const id = await (typeof affPickNative === "function" ? affPickNative((t2) => { const m = document.getElementById("as-fmsg"); if (m) m.textContent = t2 || ""; }) : Promise.resolve(null)); if (id) asstUseFile(id, null); };
}

async function asstUseFile(assetId, linkStatus) {
  const msg = document.getElementById("as-fmsg");
  if (linkStatus !== "confirmed") {
    try { await api("/api/matching/link", { method: "POST", body: { product_id: asst.product.id, asset_id: assetId, relationship_type: "primary_model" } }); }
    catch (e) { if (msg) msg.innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; return; }
  }
  await asstOpenAssetInBlender(assetId);
}

async function asstOpenAssetInBlender(assetId) {
  const box = document.getElementById("as-step");
  box.innerHTML = `<div class="as-chosen"><div><div class="muted">Product</div><b>${esc(asst.product.title)}</b></div><span class="spacer"></span><button class="ghost" id="as-back">Back</button></div>
    <h2>Opening in Blender...</h2><div class="progress"><i></i></div><p class="muted">Loading the model and sending it to Blender.</p>`;
  document.getElementById("as-back").onclick = () => asstSetStep("file");
  try { asst.scene = await api(`/api/assisted/assets/${assetId}/scene`); }
  catch (e) { box.innerHTML = `<div class="panel"><span class="tag bad">${esc(e.message)}</span> <button class="ghost" id="as-back2">Back</button></div>`; document.getElementById("as-back2").onclick = () => asstSetStep("file"); return; }
  asst.asset = asst.scene.asset;
  asst.plate = asst.scene.plates[0] ?? null;
  asst.selected = new Map();
  // snapshot current selection version so we don't consume an old confirm
  try { const cur = await api('/api/assisted/preview/selection'); asst._lastSelectionVersion = cur && cur.version ? cur.version : 0; } catch (_) { asst._lastSelectionVersion = 0; }
  // publish scene to Blender immediately
  asst.blenderLive = true;
  await asstPublishPreviewNow();
  asst.step = "blender-select";
  asstRender();
}

async function asstPublishPreviewNow() {
  if (!asst.scene || !asst.asset) return;
  const sc = asst.scene;
  const plate = asst.plate;
  const ids = sc.objects.filter((o) => sc.instances.some((i) => i.object_id === o.object_id && (plate === null || i.plate === plate))).map((o) => o.object_id);
  try {
    await api('/api/assisted/preview', { method: 'POST', body: {
      asset_id: asst.asset.asset_id,
      product_id: asst.product ? asst.product.id : null,
      plate, selected: [], colours: {}, palette: {}, object_ids: ids,
      scene: { asset: sc.asset, objects: sc.objects, instances: sc.instances, plates: sc.plates, grouping: sc.grouping, project: sc.project || null }
    }});
  } catch (_) { /* blender may not be listening yet */ }
}

let _asstSelPoll = null;
function asstStepBlenderSelect() {
  const box = document.getElementById("as-step");
  box.innerHTML = `
    <div class="as-chosen"><div><div class="muted">Product</div><b>${esc(asst.product.title)}</b></div><span class="spacer"></span><button class="ghost" id="as-back">Change file</button></div>
    <h2>Select the objects in Blender</h2>
    <p class="muted">The file <b>${esc(asst.asset ? asst.asset.filename : "")}</b> is ready for Blender.</p>
    <div class="banner"><b>In Blender</b><br>1. Open the <b>Forge</b> tab in the 3D viewport sidebar (N).<br>2. Click <b>Start live preview</b> (or <b>Fetch preview once</b>).<br>3. Select the object(s) that make up <b>ONE unit</b>.<br>4. Click <b>Confirm selection</b>.</div>
    <div id="as-sel-status" class="muted">Waiting for selection from Blender...</div>
    <div style="margin-top:12px" class="as-actions"><button class="ghost" id="as-resend">Send to Blender again</button></div>`;
  document.getElementById("as-back").onclick = () => { clearTimeout(_asstSelPoll); asstSetStep("file"); };
  document.getElementById("as-resend").onclick = async () => { await asstPublishPreviewNow(); const s = document.getElementById('as-sel-status'); if (s) s.textContent = 'Sent. Waiting for selection from Blender...'; };
  asstPollSelection();
}

async function asstPollSelection() {
  clearTimeout(_asstSelPoll);
  if (asst.step !== "blender-select") return;
  try {
    const r = await api('/api/assisted/preview/selection');
    const sameProduct = !r.product_id || r.product_id === (asst.product && asst.product.id);
    const sameAsset = !r.asset_id || r.asset_id === (asst.asset && asst.asset.asset_id);
    if (r && !r.empty && sameProduct && sameAsset && Array.isArray(r.object_ids) && r.object_ids.length) {
      // only accept a fresh selection for this product/asset
      if (r.version > (asst._lastSelectionVersion || 0)) {
        asst._lastSelectionVersion = r.version;
        await asstConfirmSelection(r.object_ids);
        return;
      }
    }
  } catch (_) { /* keep polling */ }
  _asstSelPoll = setTimeout(asstPollSelection, 1500);
}

async function asstConfirmSelection(objectIds) {
  const box = document.getElementById("as-step");
  const unique = [...new Set(objectIds.map(Number).filter((n) => Number.isFinite(n)))];
  if (!unique.length) return;
  box.innerHTML = `<h2>Saving selection...</h2><div class="progress"><i></i></div>`;
  try {
    // Save product model: one of each selected object = one unit
    const objects = unique.map((object_id) => ({ object_id, quantity: 1 }));
    asst.model = await api(`/api/products/${asst.product.id}/model`, { method: "PUT", body: { asset_id: asst.asset.asset_id, objects, notes: null } });
    asst.selected = new Map(unique.map((id) => [id, 1]));
    // move to joints step and start detection
    asst.step = "joints";
    asstRender();
  } catch (e) {
    asst.step = "blender-select";
    asstRender();
    const s = document.getElementById("as-sel-status");
    if (s) s.innerHTML = `<span class="tag bad">${esc(e.message)}</span>`;
    asstPollSelection();
  }
}

let _asstJointPoll = null;
async function asstStepJoints() {
  const box = document.getElementById("as-step");
  box.innerHTML = `
    <div class="as-chosen"><div><div class="muted">Product</div><b>${esc(asst.product.title)}</b></div><span class="spacer"></span><button class="ghost" id="as-back">Back</button></div>
    <h2>Joints</h2>
    <div id="as-joints-status" class="muted"><div class="progress"><i></i></div>Detecting joints...</div>
    <div class="banner" style="margin-top:12px"><b>In Blender</b><br>1. Click <b>Show joints</b> (or <b>Find more joints</b>) in the Forge tab.<br>2. Joint markers appear in the scene.<br>3. Select the markers for joints that <b>do exist</b>.<br>4. Click <b>Confirm selected joints (Done)</b> in Blender, or <b>Find more joints</b>.</div>
    <div class="as-actions" style="margin-top:12px"><button id="as-joints-detect">Find more joints</button><button class="primary" id="as-joints-done">Done</button></div>`;
  document.getElementById("as-back").onclick = () => { clearTimeout(_asstJointPoll); asstSetStep("blender-select"); };
  document.getElementById("as-joints-detect").onclick = () => asstDetectJoints(false);
  document.getElementById("as-joints-done").onclick = () => { clearTimeout(_asstJointPoll); asstSetStep("colours"); };
  asstDetectJoints(true); // fire and forget; UI polls for results
  asstPollJointConfirmation();
}

async function asstDetectJoints(initial) {
  const st = document.getElementById("as-joints-status");
  if (st) st.innerHTML = '<div class="progress"><i></i></div>Detecting joints... (this can take a minute for complex models)';
  try {
    await api(`/api/products/${asst.product.id}/joints/detect`, { method: "POST", body: { object_ids: null } });
    await asstRefreshJointStatus();
  } catch (e) {
    if (st) st.innerHTML = `<span class="tag bad">${esc(e.message)}</span> <button class="ghost" id="as-joints-retry">Try again</button>`;
    const rb = document.getElementById("as-joints-retry"); if (rb) rb.onclick = () => asstDetectJoints(false);
  }
}

async function asstRefreshJointStatus(detectResult) {
  const st = document.getElementById("as-joints-status");
  try {
    const data = await api(`/api/products/${asst.product.id}/joints`);
    const joints = data.joints || [];
    const counts = data.counts || {};
    const found = joints.length;
    if (st) st.innerHTML = found
      ? `<b>${found}</b> joint(s) found. <span class="tag ok">${counts.confirmed || 0} confirmed</span> <span class="tag">${counts.candidate || 0} candidate</span> <span class="tag">${counts.rejected || 0} rejected</span><div class="muted" style="margin-top:6px">Select the real joints in Blender and click <b>Confirm selected joints (Done)</b>. Use <b>Find more joints</b> if something is missing.</div>`
      : `<span class="muted">No joints detected. If this product has joints, click <b>Find more joints</b>, or click <b>Done</b> to continue.</span>`;
  } catch (e) {
    if (st) st.innerHTML = `<span class="tag bad">${esc(e.message)}</span>`;
  }
}

async function asstPollJointConfirmation() {
  clearTimeout(_asstJointPoll);
  if (asst.step !== "joints") return;
  try {
    await asstRefreshJointStatus();
  } catch (_) {}
  _asstJointPoll = setTimeout(asstPollJointConfirmation, 2000);
}

async function asstStepColours() {
  const box = document.getElementById("as-step");
  box.innerHTML = `<div class="as-chosen"><div><div class="muted">Product</div><b>${esc(asst.product.title)}</b></div><span class="spacer"></span><button class="ghost" id="as-back">Back</button></div>
    <h2>Colours</h2><div class="muted">Loading colours...</div>`;
  document.getElementById("as-back").onclick = () => asstSetStep("joints");
  try {
    const [model, fils] = await Promise.all([
      api(`/api/products/${asst.product.id}/model`),
      api("/api/filaments", { ttl: 30000 }).catch(() => ({ items: [] }))
    ]);
    asst.model = model;
    asst.filaments = fils.items || [];
  } catch (e) {
    box.innerHTML = `<div class="panel"><span class="tag bad">${esc(e.message)}</span></div>`; return;
  }
  asstRenderColours();
}

function asstRenderColours() {
  const box = document.getElementById("as-step");
  const d = asst.model || {};
  const slots = d.file_filaments || [];
  const variants = d.variants || [];
  const filaments = asst.filaments || [];
  const filOpts = (sel) => `<option value="">Leave as placeholder</option>` + filaments.filter(f => !f.is_placeholder).map(f => `<option value="${f.id}" ${String(f.id)===String(sel)?"selected":""}>${esc(f.name)}${f.colour_hex ? "" : ""}</option>`).join("");

  if (!slots.length) {
    box.innerHTML = `<div class="as-chosen"><div><div class="muted">Product</div><b>${esc(asst.product.title)}</b></div><span class="spacer"></span><button class="ghost" id="as-back">Back</button></div>
      <h2>Colours</h2><p class="muted">No colour slots found in this file.</p>
      <div class="as-actions"><button class="primary" id="as-next">Next</button></div>`;
    document.getElementById("as-back").onclick = () => asstSetStep("joints");
    document.getElementById("as-next").onclick = () => asstSetStep("slice");
    return;
  }

  // single-variant focus (common case) but show all
  const variantBlocks = variants.map((v) => {
    const maps = v.paint_colours || [];
    const rows = slots.map((slot) => {
      const m = maps.find(x => x.paint_filament === slot.number) || {};
      const selected = m.filament ? m.filament.id : "";
      const swatch = slot.colour ? `<span class="sw" style="background:${esc(slot.colour)}"></span>` : `<span class="sw" style="background:#888"></span>`;
      return `<div class="as-row" style="align-items:center;margin:6px 0">
        <div style="min-width:220px">${swatch} <b>Slot ${slot.number}</b> <span class="muted">${esc(slot.type || "")} ${esc(slot.colour || "")}</span></div>
        <label class="grow">Filament <select data-map="${v.id}:${slot.number}">${filOpts(selected)}</select></label>
      </div>`;
    }).join("");
    return `<div class="panel" style="margin:10px 0"><div style="font-weight:600;margin-bottom:6px">${esc(v.title || ("Variant " + v.id))}</div>${rows}</div>`;
  }).join("");

  box.innerHTML = `
    <div class="as-chosen"><div><div class="muted">Product</div><b>${esc(asst.product.title)}</b></div><span class="spacer"></span><button class="ghost" id="as-back">Back</button></div>
    <h2>Colours</h2>
    <p class="muted">Map each file colour to a filament, or leave it as a placeholder.</p>
    <div id="as-colours">${variantBlocks || '<div class="muted">No variants found.</div>'}</div>
    <div id="as-colmsg" class="muted" style="margin-top:8px"></div>
    <div class="as-actions" style="margin-top:12px"><button class="primary" id="as-next">Next</button></div>`;
  document.getElementById("as-back").onclick = () => asstSetStep("joints");
  document.getElementById("as-next").onclick = () => asstSetStep("slice");

  box.querySelectorAll("[data-map]").forEach((sel) => {
    sel.onchange = async () => {
      const [vid, slotNum] = sel.dataset.map.split(":").map(Number);
      const val = sel.value ? Number(sel.value) : null;
      const msg = document.getElementById("as-colmsg");
      try {
        if (val === null) {
          // leave as placeholder: use placeholder-colours endpoint
          await api(`/api/products/${asst.product.id}/variants/${vid}/placeholder-colours`, { method: "POST", body: { slots: [slotNum] } });
        } else {
          await api(`/api/products/${asst.product.id}/variants/${vid}/paint-colours`, { method: "PUT", body: { colours: { [slotNum]: val } } });
        }
        if (msg) msg.innerHTML = '<span class="tag ok">Saved</span>';
        // refresh model quietly
        asst.model = await api(`/api/products/${asst.product.id}/model`);
      } catch (e) {
        if (msg) msg.innerHTML = `<span class="tag bad">${esc(e.message)}</span>`;
      }
    };
  });
}

let _asstSlicePoll = null;
async function asstStepSlice() {
  const box = document.getElementById("as-step");
  box.innerHTML = `<div class="as-chosen"><div><div class="muted">Product</div><b>${esc(asst.product.title)}</b></div><span class="spacer"></span><button class="ghost" id="as-back">Back</button></div>
    <h2>Slice</h2><div class="muted">Loading printers...</div>`;
  document.getElementById("as-back").onclick = () => { clearTimeout(_asstSlicePoll); asstSetStep("colours"); };
  let printers = [], profiles = [];
  try {
    const [pr, pf] = await Promise.all([api('/api/printers'), api('/api/slicing/profiles')]);
    printers = pr.items || []; profiles = pf.items || [];
  } catch (e) { /* ignore */ }
  asst._printers = printers; asst._profiles = profiles;
  const printerOpts = `<option value="">(default)</option>` + printers.map(p => `<option value="${p.id}" ${String(asst._printerId||"")===String(p.id)?"selected":""}>${esc(p.name)}</option>`).join("");
  // filament type: simple choice
  const filType = asst._filamentType || "PLA";
  box.innerHTML = `
    <div class="as-chosen"><div><div class="muted">Product</div><b>${esc(asst.product.title)}</b></div><span class="spacer"></span><button class="ghost" id="as-back">Back</button></div>
    <h2>Slice</h2>
    <div class="as-row">
      <label>Printer <select id="as-printer">${printerOpts}</select></label>
      <label>Filament type <select id="as-filtype"><option ${filType==="PLA"?"selected":""}>PLA</option><option ${filType==="PETG"?"selected":""}>PETG</option><option ${filType==="ABS"?"selected":""}>ABS</option><option ${filType==="TPU"?"selected":""}>TPU</option></select></label>
    </div>
    <div class="as-actions" style="margin-top:10px"><button class="primary" id="as-slice-go">Slice</button> <span id="as-slice-msg" class="muted"></span></div>
    <div id="as-slice-result" style="margin-top:12px"></div>`;
  document.getElementById("as-back").onclick = () => { clearTimeout(_asstSlicePoll); asstSetStep("colours"); };
  document.getElementById("as-slice-go").onclick = asstRunSlice;
}

async function asstRunSlice() {
  const msg = document.getElementById("as-slice-msg");
  const result = document.getElementById("as-slice-result");
  const printerId = document.getElementById("as-printer").value ? Number(document.getElementById("as-printer").value) : null;
  asst._printerId = printerId;
  asst._filamentType = document.getElementById("as-filtype").value;
  if (msg) msg.textContent = "Starting slice...";
  try {
    const job = await api(`/api/assisted/products/${asst.product.id}/slice`, { method: "POST", body: { slicer: "auto", printer_id: printerId, machine_profile_id: null, process_profile_id: null, reference_variant_id: null, exclude_object_ids: [] } });
    if (msg) msg.textContent = "Slicing...";
    asstPollSliceJob(job.id);
  } catch (e) {
    if (msg) msg.innerHTML = `<span class="tag bad">${esc(e.message)}</span>`;
  }
}

async function asstPollSliceJob(jobId) {
  clearTimeout(_asstSlicePoll);
  const msg = document.getElementById("as-slice-msg");
  const result = document.getElementById("as-slice-result");
  try {
    const j = await api(`/api/slicing/jobs/${jobId}`);
    if (j.status === "completed") {
      if (msg) msg.innerHTML = '<span class="tag ok">Slice complete</span>';
      if (result) result.innerHTML = `<div class="banner ok"><b>Done.</b> ${j.print_time_seconds ? `Print time: ${fmtDuration(j.print_time_seconds)}. ` : ""}${j.filament_grams ? `Filament: ${Number(j.filament_grams).toFixed(1)} g.` : ""}</div>
        <div class="as-actions" style="margin-top:10px"><button class="primary" id="as-to-done">Next</button></div>`;
      const n = document.getElementById("as-to-done"); if (n) n.onclick = () => asstSetStep("render");
      return;
    } else if (j.status === "failed" || j.status === "cancelled") {
      if (msg) msg.innerHTML = `<span class="tag bad">${esc(j.error || j.status)}</span>`;
      return;
    } else {
      if (msg) msg.textContent = `Slicing... (${j.status})`;
    }
  } catch (e) {
    if (msg) msg.innerHTML = `<span class="tag bad">${esc(e.message)}</span>`;
    return;
  }
  _asstSlicePoll = setTimeout(() => asstPollSliceJob(jobId), 1500);
}

async function asstStepRender() {
  const box = document.getElementById("as-step");
  box.innerHTML = `<div class="as-chosen"><div><div class="muted">Product</div><b>${esc(asst.product.title)}</b></div><span class="spacer"></span><button class="ghost" id="as-back">Back</button></div>
    <h2>Render in Blender</h2>
    <p class="muted">Build/open the render scene in Blender. Pose the armature, set camera and lighting, then render. Save poses/camera/lighting setups in Blender.</p>
    <div class="as-actions"><button id="as-render-open">Open render scene in Blender</button><button id="as-render-build">Build render scene</button></div>
    <div id="as-render-msg" class="muted" style="margin-top:8px"></div>
    <div class="as-actions" style="margin-top:14px"><button class="primary" id="as-render-done">Done</button></div>`;
  document.getElementById("as-back").onclick = () => asstSetStep("slice");
  document.getElementById("as-render-done").onclick = () => asstSetStep("done");
  document.getElementById("as-render-open").onclick = async () => {
    const m = document.getElementById("as-render-msg"); if (m) m.textContent = "Opening in Blender...";
    try { await api(`/api/products/${asst.product.id}/render-scene/open`, { method: "POST" }); if (m) m.innerHTML = '<span class="tag ok">Blender opening</span>'; }
    catch (e) { if (m) m.innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; }
  };
  document.getElementById("as-render-build").onclick = async () => {
    const m = document.getElementById("as-render-msg"); if (m) m.textContent = "Building render scene...";
    try { await api(`/api/products/${asst.product.id}/render-scene/build`, { method: "POST", body: { variant_id: null, replace: false } }); if (m) m.innerHTML = '<span class="tag ok">Build started</span>'; }
    catch (e) { if (m) m.innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; }
  };
}

function asstStepDone() {
  const box = document.getElementById("as-step");
  box.innerHTML = `
    <h2>Done</h2>
    <div class="banner ok"><b>Saved.</b> Product setup is complete for this pass.</div>
    <div class="as-actions" style="margin-top:12px"><button class="primary" id="as-next-product">Pick next product</button></div>`;
  document.getElementById("as-next-product").onclick = () => {
    clearTimeout(_asstSelPoll); clearTimeout(_asstJointPoll); clearTimeout(_asstSlicePoll);
    asst.product = null; asst.model = null; asst.scene = null; asst.asset = null; asst.selected = new Map();
    asstSetStep("pick");
  };
}

function asstStepNext() { asstStepDone(); }

// Keep a minimal stub for code that calls these from older slices (safe no-ops).
function asstRenderSlice() {}
function asstRenderSlots() {}
function asstRenderVariants() {}
function asstApplyColours() { asstPublishPreview(); }
function asstProgress() {}
function asstOpenStep() {}
function asstGoStage() {}
