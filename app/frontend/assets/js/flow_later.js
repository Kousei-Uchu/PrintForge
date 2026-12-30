/* Partial flows: leave posing (and the renders that need it) for a second pass. */
const laterError = (e) => { const box = document.getElementById("as-step"); if (box) box.insertAdjacentHTML("afterbegin", `<div class="banner">${esc(e.message)}</div>`); };
const skipPosing = () => { try { return localStorage.getItem("forge.skip.posing") === "1"; } catch (_) { return false; } };
const markLater = (id, later) => api(`/api/flow/later/${id}`, { method: "PUT", body: { later } });

async function asstSkipPosing() {
  await markLater(asst.product.id, true);
  asst.skipped = true;
  asstSetStep("done");
}

async function asstPoseNow(id, title) {
  const { model } = await api(`/api/products/${id}/model`);
  await asstChooseProduct(id, title);
  if (!model?.asset) return;                        // no file any more: start at "Find its file"
  asst.asset = model.asset;
  asst.resume = true;                               // posing this one even while skipping is on
  asstSetStep("pose");
}

async function asstLaterPanel(box) {
  const rows = await api("/api/flow/later");
  if (!box.isConnected) return;
  box.insertAdjacentHTML("beforeend", `<div id="as-later"><p><label><input type="checkbox" data-skip ${skipPosing() ? "checked" : ""}>
    Skip posing for now (and the renders that need it)</label></p>
    ${rows.length ? `<h3>Waiting to be posed (${rows.length})</h3>` : ""}
    ${rows.map((r) => `<p>${esc(r.title)} <button data-pose="${r.id}">Pose now</button> <button class="ghost" data-drop="${r.id}">Remove</button></p>`).join("")}</div>`);
  const panel = box.querySelector("#as-later");
  panel.querySelector("[data-skip]").onchange = (e) => { try { localStorage.setItem("forge.skip.posing", e.target.checked ? "1" : ""); } catch (_) {} };
  panel.querySelectorAll("[data-pose]").forEach((b) => b.onclick = () => asstPoseNow(+b.dataset.pose, rows.find((r) => r.id === +b.dataset.pose).title).catch(laterError));
  panel.querySelectorAll("[data-drop]").forEach((b) => b.onclick = () => markLater(+b.dataset.drop, false).then(() => { panel.remove(); return asstLaterPanel(box); }).catch(laterError));
}
