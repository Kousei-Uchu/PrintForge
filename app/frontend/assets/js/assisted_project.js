"use strict";
/* Step 3: arrange one unit of the product in the slicer. Whatever is in the saved project is the product. */

let _aspTimer = null;

function asstStepProject() {
  clearTimeout(_aspTimer);
  const box = document.getElementById("as-step"), productId = asst.product.id, assetId = asst.pendingAsset;
  box.innerHTML = `<div class="as-chosen"><div><div class="muted">Product</div><b>${esc(asst.product.title)}</b></div><span class="spacer"></span><button class="ghost" id="as-back">Change file</button></div>
    <h2>Set it up in the slicer</h2>
    <p class="muted">Leave exactly the objects and parts that make one unit, arrange or assemble them, then press Save.</p>
    <div class="as-actions"><select id="asp-slicer"><option value="bambu_studio">Bambu Studio</option><option value="orcaslicer">OrcaSlicer</option></select>
      <button class="primary" id="asp-open">Open in slicer</button><button id="asp-skip">Use the file as it is</button></div>
    <div id="asp-msg" class="muted" role="status"></div>`;
  const msg = document.getElementById("asp-msg");
  document.getElementById("as-back").onclick = () => { clearTimeout(_aspTimer); asstSetStep("file"); };
  document.getElementById("asp-skip").onclick = () => { clearTimeout(_aspTimer); asstOpenAsset(assetId); };

  const watch = async () => {
    if (!msg.isConnected || asst.product?.id !== productId) return;
    try {
      const s = await api(`/api/assisted/products/${productId}/project`);
      if (s.state === "saved") { await asstFileFirstLink(productId, asst.product.title, s.asset_id, true); return; }
      msg.textContent = s.state === "saving" ? "The slicer is writing the file…" : `Waiting for you to press Save. File: ${s.path}`;
    } catch (e) { msg.textContent = e.message; }
    _aspTimer = setTimeout(watch, 2000);
  };
  document.getElementById("asp-open").onclick = async () => {
    msg.textContent = "Opening…";
    try {
      const out = await api(`/api/assisted/products/${productId}/project`, { method: "POST",
        body: { asset_ids: [assetId], slicer: document.getElementById("asp-slicer").value } });
      if (out.launch_error) msg.textContent = `${out.launch_error}. Open ${out.path} yourself and save it.`;
      clearTimeout(_aspTimer);
      _aspTimer = setTimeout(watch, 2000);
    } catch (e) { msg.textContent = e.message; }
  };
}

/* Take every object in the file as the product (as many of each as the file holds) and move on to colours. */
async function asstOpenAsset(assetId) {
  const box = document.getElementById("as-step");
  box.innerHTML = '<h2>Reading the project…</h2><div class="progress"><i></i></div>';
  try {
    asst.scene = await api(`/api/assisted/assets/${assetId}/scene`);
    asst.asset = asst.scene.asset;
    asst.plate = asst.scene.plates[0] ?? null;
    const counts = new Map();
    for (const i of asst.scene.instances) counts.set(i.object_id, (counts.get(i.object_id) || 0) + 1);
    const objects = [...counts].map(([object_id, quantity]) => ({ object_id, quantity }));
    asst.model = await api(`/api/products/${asst.product.id}/model`, { method: "PUT", body: { asset_id: assetId, objects, notes: null } });
    asst.selected = counts;
    asstSendToJointlab().catch(() => {});        // solve during colours and slicing; the Pose step reports errors
    asstSetStep("colours");
  } catch (e) {
    box.innerHTML = `<span class="tag bad">${esc(e.message)}</span> <button class="ghost" id="as-back">Back</button>`;
    document.getElementById("as-back").onclick = () => asstSetStep("file");
  }
}
