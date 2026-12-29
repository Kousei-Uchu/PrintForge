"use strict";
/* Assisted mode, file first (D74): when you know the file and not the product. Choose a file (search, your computer's file dialog, the browser's file
   chooser or a pasted path), see the products it looks like (or search for one), and Forge links the two and opens the plate. */

const aff = { asset: null };

/** Find (or add) a library file from a path or a content hash. Returns the asset id, or null after telling `setMsg` why not. */
async function affLocate(body, setMsg) {
  setMsg("Looking...");
  try {
    const r = await api("/api/assets/locate", { method: "POST", body });
    if (!r.found) { setMsg(r.reason); return null; }
    setMsg(r.indexed_now ? "That file was new to Forge and has been added to the library." : "");
    return r.asset.id;
  } catch (e) { setMsg(e.message); return null; }
}

/** This computer's own file dialog (Forge runs on this machine), then the same lookup. */
async function affPickNative(setMsg) {
  setMsg("Waiting for the file dialog...");
  try {
    const r = await api("/api/assets/pick-file", { method: "POST" });
    if (!r.path) { setMsg(r.error || ""); return null; }
    return await affLocate({ path: r.path }, setMsg);
  } catch (e) { setMsg(e.message); return null; }
}

function asstFileFirstPanel() {
  return `<div class="panel"><h2>Start from a file</h2>
    <div class="as-actions"><input id="af-q" class="grow" placeholder="Search file names">
      <button class="ghost" id="af-native" title="Opens this computer's file dialog">Choose file...</button>
      <label class="ghost" style="cursor:pointer">Browse... <input type="file" id="af-browser" accept=".3mf,.stl,.obj" hidden></label></div>
    <div class="as-actions"><input id="af-path" class="grow" placeholder="or paste the full path"><button class="ghost" id="af-usepath">Use path</button></div>
    <div class="muted" id="af-msg"></div><div id="af-list"></div><div id="af-products"></div></div>`;
}

function asstFileFirstBind() {
  const msg = (t) => { document.getElementById("af-msg").textContent = t || ""; };
  let t; document.getElementById("af-q").addEventListener("input", (e) => { clearTimeout(t); t = setTimeout(async () => {
    const q = e.target.value.trim(), box = document.getElementById("af-list");
    if (q.length < 2) { box.innerHTML = ""; return; }
    const { items } = await api(`/api/assets?q=${encodeURIComponent(q)}&view=sources&page_size=12`);
    const ok = items.filter((a) => [".3mf", ".stl", ".obj"].includes(a.extension));
    box.innerHTML = ok.length ? `<div class="as-list">${ok.map((a) => `<div class="as-item cand" tabindex="0" data-aff="${a.id}"><div class="body"><div class="title">${esc(a.filename)}</div><div class="sub mono">${esc(a.virtual_path)}</div></div></div>`).join("")}</div>` : '<div class="muted">No 3MF, STL or OBJ files match.</div>';
    box.querySelectorAll("[data-aff]").forEach((r) => r.onclick = () => asstFileChosen(Number(r.dataset.aff)));
  }, 250); });
  const locate = async (body) => { const id = await affLocate(body, msg); if (id) await asstFileChosen(id); };
  document.getElementById("af-native").onclick = async () => { const id = await affPickNative(msg); if (id) await asstFileChosen(id); };
  document.getElementById("af-usepath").onclick = () => { const p = document.getElementById("af-path").value.trim(); if (p) locate({ path: p }); };
  document.getElementById("af-browser").onchange = async (e) => {
    const f = e.target.files[0]; if (!f) return;
    msg("Reading the file to find its twin in the library...");
    const buf = await f.arrayBuffer(), h = await crypto.subtle.digest("SHA-256", buf);
    locate({ sha256: [...new Uint8Array(h)].map((b) => b.toString(16).padStart(2, "0")).join("") });
  };
}

async function asstFileChosen(assetId) {
  const box = document.getElementById("af-products");
  box.innerHTML = '<div class="muted">Finding products this file looks like...</div>';
  const [{ items }, found] = await Promise.all([api(`/api/assisted/assets/${assetId}/product-suggestions?limit=8`), api(`/api/assets/${assetId}`).catch(() => null)]);
  aff.asset = { id: assetId, name: found ? found.filename : `file ${assetId}` };
  box.innerHTML = `<h3>Which product is <i>${esc(aff.asset.name)}</i> for?</h3>
    ${items.length ? `<div class="as-list">${items.map((p) => `<div class="as-item cand" tabindex="0" data-affp="${p.product_id}" data-t="${esc(p.title)}"><div class="body"><div class="title">${esc(p.title)}</div>
      <div class="sub">${esc(p.vendor || "")} ${p.collections.map((c) => `<span class="tag">${esc(c)}</span>`).join(" ")}</div></div><div class="side"><span class="tag">${p.score} pts</span></div></div>`).join("")}</div>`
      : '<div class="muted">No product looks like this file by name.</div>'}
    <div class="as-actions" style="margin-top:10px"><input id="af-pq" class="grow" placeholder="Search products by title, SKU, tag or collection"></div><div id="af-plist"></div>`;
  const pick = (id, title) => asstFileFirstLink(id, title, assetId);
  box.querySelectorAll("[data-affp]").forEach((r) => r.onclick = () => pick(Number(r.dataset.affp), r.dataset.t));
  let t; document.getElementById("af-pq").addEventListener("input", (e) => { clearTimeout(t); t = setTimeout(async () => {
    const q = e.target.value.trim(); if (!q) { document.getElementById("af-plist").innerHTML = ""; return; }
    const { items: ps } = await api(`/api/products?page_size=10&q=${encodeURIComponent(q)}`);
    const l = document.getElementById("af-plist");
    l.innerHTML = `<div class="as-list">${ps.map((p) => `<div class="as-item cand" tabindex="0" data-affq="${p.id}" data-t="${esc(p.title)}"><div class="body"><div class="title">${esc(p.title)}</div><div class="sub">${esc(p.vendor || "")}</div></div></div>`).join("")}</div>`;
    l.querySelectorAll("[data-affq]").forEach((r) => r.onclick = () => pick(Number(r.dataset.affq), r.dataset.t));
  }, 250); });
}

/* saved: the file has just come out of the slicer, so there is no need to offer the slicer again. */
async function asstFileFirstLink(productId, title, assetId, saved = false) {
  try { await api("/api/matching/link", { method: "POST", body: { product_id: productId, asset_id: assetId, relationship_type: "primary_model" } }); }
  catch (e) { (document.getElementById("af-msg") || document.getElementById("asm-msg")).textContent = e.message; return; }
  await asstChooseProduct(productId, title, { open: false });
  if (saved) return asstOpenAsset(assetId);
  asst.pendingAsset = assetId;
  asstSetStep("project");
}
