/* A product split over several files: pick them, Forge combines them and opens the slicer, and carries on when you press Save. */
"use strict";
let _asmTimer = null;

function asstMergePanel() {
  clearTimeout(_asmTimer);
  const box = document.getElementById("as-merge");
  if (!box) return;
  const productId = asst.product.id, title = asst.product.title, chosen = new Map();
  box.innerHTML = `<h3 style="margin-top:18px">Product split over several files?</h3>
    <p class="muted">Add each file, then combine them. Arrange and assemble in the slicer, and press Save there.</p>
    <div class="as-actions"><input id="asm-q" class="grow" type="search" placeholder="Search for a 3MF to add"></div>
    <div id="asm-found"></div><div id="asm-chosen"></div>
    <div class="as-actions"><select id="asm-slicer"><option value="bambu_studio">Bambu Studio</option><option value="orcaslicer">OrcaSlicer</option></select>
      <button class="primary" id="asm-go" disabled>Combine and open</button></div>
    <div id="asm-msg" class="muted"></div>`;
  const el = (id) => box.querySelector(id), say = (t) => { el("#asm-msg").textContent = t; };
  const rows = (list, action) => `<div class="as-list" style="margin:8px 0">${list.map((a) => `<div class="as-item"><div class="body"><div class="title">${esc(a.filename)}</div>
    <div class="sub mono">${esc(a.virtual_path || "")}</div></div><div class="side"><button class="ghost" data-id="${a.id}">${action}</button></div></div>`).join("")}</div>`;
  const draw = () => {
    el("#asm-chosen").innerHTML = chosen.size ? `<b>${chosen.size} chosen</b>` + rows([...chosen.values()], "Remove") : "";
    el("#asm-chosen").querySelectorAll("[data-id]").forEach((b) => b.onclick = () => { chosen.delete(Number(b.dataset.id)); draw(); });
    el("#asm-go").disabled = !chosen.size;
  };
  let typing;
  el("#asm-q").addEventListener("input", () => {
    clearTimeout(typing);
    typing = setTimeout(async () => {
      const q = el("#asm-q").value.trim();
      if (!q) { el("#asm-found").innerHTML = ""; return; }
      const r = await api(`/api/assets?page_size=15&availability=available&extension=3mf&q=${encodeURIComponent(q)}`);
      el("#asm-found").innerHTML = r.items.length ? rows(r.items, "Add") : '<div class="muted">No 3MF files match.</div>';
      el("#asm-found").querySelectorAll("[data-id]").forEach((b) => b.onclick = () => { const a = r.items.find((x) => x.id === Number(b.dataset.id)); chosen.set(a.id, a); draw(); });
    }, 250);
  });
  const watch = async () => {
    if (!box.isConnected || asst.product?.id !== productId) return;
    try {
      const s = await api(`/api/assisted/products/${productId}/project`);
      if (s.state === "saved") { say("Saved. Carrying on with the saved project..."); await asstFileFirstLink(productId, title, s.asset_id, true); return; }
      say(s.state === "saving" ? "The slicer is writing the file..." : `Waiting for you to press Save in the slicer. File: ${s.path}`);
    } catch (e) { say(e.message); }
    _asmTimer = setTimeout(watch, 2000);
  };
  el("#asm-go").onclick = async () => {
    el("#asm-go").disabled = true;
    say("Combining the files...");
    try {
      const out = await api(`/api/assisted/products/${productId}/project`, { method: "POST", body: { asset_ids: [...chosen.keys()], slicer: el("#asm-slicer").value } });
      const notes = out.warnings.map((w) => `<li>${esc(w)}</li>`).join("");
      if (notes) el("#asm-msg").insertAdjacentHTML("beforebegin", `<ul class="muted">${notes}</ul>`);
      if (out.launch_error) say(`${out.launch_error}. Open this file yourself and save it: ${out.path}`);
      clearTimeout(_asmTimer);
      _asmTimer = setTimeout(watch, 2000);
    } catch (e) { say(e.message); el("#asm-go").disabled = false; }
  };
  api(`/api/assisted/products/${productId}/project`).then((s) => { if (s.state === "waiting" || s.state === "saving") watch(); }).catch(() => {});
}
