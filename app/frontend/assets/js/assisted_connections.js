"use strict";
/* Assisted mode, ball-and-socket connections (D74). Choose the BODY piece(s) (they stay put) and the APPENDAGE piece(s) (they move together onto the body),
   from the list or by clicking them on the plate, then Forge finds the ball and the socket between them (the `connect_joints` module) and shows the assembled pose.
   This is a preview and a Blender scene only: slicing, the plate Forge writes and the saved layer heights keep every object's own place and orientation in the file.
   Depends on assisted.js (the `asst` state and the viewer). */

const acn = { body: new Set(), app: new Set(), bodyText: "", appText: "", picking: null, tol: 0.8, face: true, twist: 0, limb: "auto", solved: null, saved: [], shown: new Map(), busy: false, msg: "", name: "" };

function acnObjects() {
  const sc = asst.scene; if (!sc) return [];
  const here = new Set(sc.instances.filter((i) => asst.plate === null || i.plate === asst.plate).map((i) => i.object_id));
  return sc.objects.filter((o) => here.has(o.object_id));
}
function acnIds(set, text) {
  const extra = String(text || "").split(/[\s,;]+/).filter(Boolean);
  return [...new Set([...[...set].map(String), ...extra])];
}
function acnSameFile() {
  const m = asst.model && asst.model.model, sc = asst.scene;
  return !!(m && m.asset && sc && sc.asset && m.asset.asset_id === sc.asset.asset_id);
}

async function asstRenderConnections() {
  const box = document.getElementById("as-conn");
  if (!box) return;
  if (acn.pid !== (asst.product && asst.product.id)) {                       // another product: nothing carries over
    acn.pid = asst.product && asst.product.id; acn.body.clear(); acn.app.clear(); acn.bodyText = acn.appText = ""; acn.picking = null; acn.solved = null; acn.shown.clear(); acn.msg = "";
  }
  const m = asst.model && asst.model.model;
  if (!m) { box.innerHTML = '<div class="panel muted">Save the product model first (step 3); connections are solved on the saved model file.</div>'; acn.saved = []; return; }
  try { acn.saved = (await api(`/api/products/${asst.product.id}/connections`)).items; }
  catch (e) { box.innerHTML = `<div class="panel"><span class="tag bad">${esc(e.message)}</span></div>`; return; }
  acnDraw();
}

function acnNameOf(id) {
  const o = asst.scene && asst.scene.objects.find((x) => String(x.object_id) === String(id));
  return o ? `${o.name || "object"} (${id})` : String(id);
}

function acnDraw() {
  const box = document.getElementById("as-conn"); if (!box || !(asst.model && asst.model.model)) return;
  const objs = acnObjects(), same = acnSameFile(), s = acn.solved;
  const rows = objs.map((o) => `<tr><td>${esc(o.name || "object")} <span class="muted">(${o.object_id})</span></td>
      <td><input type="checkbox" data-cb="${o.object_id}" ${acn.body.has(o.object_id) ? "checked" : ""}></td>
      <td><input type="checkbox" data-ca="${o.object_id}" ${acn.app.has(o.object_id) ? "checked" : ""}></td></tr>`).join("");
  const result = !s ? "" : s.found
    ? `<div class="panel"><span class="tag ok">Ball and socket found</span>
        <div class="muted">Moves ${s.result.moved_ids.map(acnNameOf).map(esc).join(", ")} onto ${esc(acnNameOf(s.result.body))}. Pivot (the ball centre, in the body's own axes): ${(s.result.joint && s.result.joint.pivot ? s.result.joint.pivot.map((x) => Math.round(x * 100) / 100).join(", ") : "-")} mm.</div>
        ${s.result.whole_objects_only ? "" : '<div class="muted"><span class="tag warn">parts</span> Pieces inside an object cannot be moved in the viewer or the render scene yet; the connection can still be saved.</div>'}
        <div class="toolbar"><input id="acn-name" placeholder="Name (optional)" size="22" value="${esc(acn.name)}"><button class="primary" id="acn-save">Save connection</button></div></div>`
    : `<div class="panel"><span class="tag warn">No ball and socket found</span> <span class="muted">${esc(s.reason)}</span></div>`;
  box.innerHTML = `<div class="panel"><h2>Connect pieces (ball and socket)</h2>
    <div class="muted">Pick the <b>body</b> (stays put) and the <b>appendage</b> (moves onto it). Preview only: printing, layers and saved data keep every object's own place in the file.</div>
    ${same ? "" : '<div class="muted"><span class="tag warn">other file</span> The plate on show is not the saved model file; connections are solved on the saved one.</div>'}
    ${objs.length ? `<table><thead><tr><th>Object on this plate</th><th>Body</th><th>Appendage</th></tr></thead><tbody>${rows}</tbody></table>` : '<div class="muted">Open the model file (step 2) to list its objects.</div>'}
    <div class="toolbar"><button class="${acn.picking === "body" ? "primary" : "ghost"}" id="acn-pickb">${acn.picking === "body" ? "Click bodies on the plate... (done)" : "Pick body on plate"}</button>
      <button class="${acn.picking === "app" ? "primary" : "ghost"}" id="acn-picka">${acn.picking === "app" ? "Click appendages on the plate... (done)" : "Pick appendage on plate"}</button></div>
    <div class="toolbar"><input id="acn-bt" placeholder='body parts, e.g. 4/2' size="16" value="${esc(acn.bodyText)}" title="Ids of parts inside an object: object/part"><input id="acn-at" placeholder="appendage parts" size="16" value="${esc(acn.appText)}">
      <label class="muted">tolerance <input id="acn-tol" type="number" step="0.1" min="0.1" max="10" value="${acn.tol}" style="width:60px"> mm</label>
      <label class="muted"><input type="checkbox" id="acn-face" ${acn.face ? "checked" : ""}> match facing</label>
      <label class="muted" title="Which way the moved piece points once seated: legs hang down, heads and tails point away from the body (auto decides from where the joint sits on the body)">points <select id="acn-limb">${[["auto", "auto"], ["down", "down"], ["outward", "away from body"]].map(([v, l]) => `<option value="${v}" ${acn.limb === v ? "selected" : ""}>${l}</option>`).join("")}</select></label>
      <label class="muted" title="Turn the appendage about its neck if it came out rotated (a leg with its front facing down)">twist <select id="acn-twist">${[-90, 0, 90, 180].map((d) => `<option value="${d}" ${acn.twist === d ? "selected" : ""}>${d > 0 ? "+" : ""}${d}&deg;</option>`).join("")}</select></label></div>
    <div class="toolbar"><button class="primary" id="acn-solve" ${acn.busy ? "disabled" : ""}>Find ball and socket</button><button class="ghost" id="acn-reset">Clear choices</button><span class="muted" id="acn-msg">${esc(acn.msg)}</span></div></div>
    ${result}
    <div class="panel"><h3>Saved connections</h3>${acn.saved.length ? `<table><tbody>${acn.saved.map((c) => `<tr><td>${esc(c.name)} ${c.stale ? '<span class="tag warn" title="the file changed since this was solved">stale</span>' : ""}
        ${c.whole_objects_only ? "" : '<span class="tag" title="not built into the render scene">parts</span>'}<div class="muted">${(c.moved_ids || []).map(acnNameOf).map(esc).join(", ")} onto ${esc(acnNameOf(c.body))}</div></td>
        <td><button class="ghost" data-acs="${c.id}" ${c.whole_objects_only && !c.stale ? "" : "disabled"}>${acn.shown.has("c" + c.id) ? "Hide" : "Show assembled"}</button> <button class="ghost" data-acd="${c.id}">Delete</button></td></tr>`).join("")}</tbody></table>`
      : '<div class="muted">None yet.</div>'}</div>`;
  acnBind(box);
}

function acnBind(box) {
  box.querySelectorAll("[data-cb]").forEach((c) => c.onchange = () => { const id = Number(c.dataset.cb); if (c.checked) { acn.body.add(id); acn.app.delete(id); } else acn.body.delete(id); acnInvalidate(); acnDraw(); });
  box.querySelectorAll("[data-ca]").forEach((c) => c.onchange = () => { const id = Number(c.dataset.ca); if (c.checked) { acn.app.add(id); acn.body.delete(id); } else acn.app.delete(id); acnInvalidate(); acnDraw(); });
  const q = (id) => document.getElementById(id);
  q("acn-bt").onchange = (e) => { acn.bodyText = e.target.value; acnInvalidate(); };
  q("acn-at").onchange = (e) => { acn.appText = e.target.value; acnInvalidate(); };
  q("acn-tol").onchange = (e) => { acn.tol = Math.max(0.1, Math.min(10, Number(e.target.value) || 0.8)); acnInvalidate(); };
  q("acn-face").onchange = (e) => { acn.face = e.target.checked; acnInvalidate(); };
  q("acn-limb").onchange = (e) => { acn.limb = e.target.value; acnSolve(false); };
  q("acn-twist").onchange = (e) => { acn.twist = Number(e.target.value) || 0; acnSolve(false); };
  q("acn-pickb").onclick = () => acnPicking("body");
  q("acn-picka").onclick = () => acnPicking("app");
  q("acn-reset").onclick = () => { acn.body.clear(); acn.app.clear(); acn.bodyText = acn.appText = ""; acn.picking = null; acnInvalidate(); acnHideShown("solve"); asstRefreshScene(); acnDraw(); };
  q("acn-solve").onclick = () => acnSolve(false);
  const sv = q("acn-save"); if (sv) sv.onclick = () => { acn.name = q("acn-name").value; acnSolve(true); };
  box.querySelectorAll("[data-acs]").forEach((b) => b.onclick = () => acnToggleSaved(Number(b.dataset.acs)));
  box.querySelectorAll("[data-acd]").forEach((b) => b.onclick = async () => {
    try { await api(`/api/connections/${b.dataset.acd}`, { method: "DELETE" }); acnHideShown("c" + b.dataset.acd); await asstRenderConnections(); }
    catch (e) { acn.msg = e.message; acnDraw(); }
  });
}

function acnInvalidate() { acn.solved = null; acnHideShown("solve"); }

function acnPicking(role) {
  acn.picking = acn.picking === role ? null : role;
  if (acn.picking) { if (asst.viewer) asst.viewer.setSelection([...acn.body, ...acn.app]); }        // the plate view sits beside the steps, so this panel stays open
  else asstRefreshScene();
  acnDraw();
}

// Called by assisted.js when an object is clicked on the plate; true = the click was used to pick a body or an appendage.
function asstConnPick(id) {
  if (!acn.picking) return false;
  const mine = acn.picking === "body" ? acn.body : acn.app, other = acn.picking === "body" ? acn.app : acn.body;
  if (mine.has(id)) mine.delete(id); else { mine.add(id); other.delete(id); }
  acnInvalidate();
  if (asst.viewer) asst.viewer.setSelection([...acn.body, ...acn.app]);
  acnDraw();
  return true;
}

function acnShow(key, ids, matrix) {
  if (!asst.viewer || !asst.viewer.setAssembly) return;
  acnHideShown(key);
  ids.forEach((id) => asst.viewer.setAssembly(Number(id), matrix));
  acn.shown.set(key, { ids, matrix });
}
function acnHideShown(key) {
  const s = acn.shown.get(key); if (!s) return;
  if (asst.viewer && asst.viewer.setAssembly) s.ids.forEach((id) => asst.viewer.setAssembly(Number(id), null));
  acn.shown.delete(key);
}
// the plate view was rebuilt (another plate, another file): put the assembled poses back
function acnReshow() { for (const [k, s] of [...acn.shown]) { acn.shown.delete(k); acnShow(k, s.ids, s.matrix); } }

async function acnSolve(save) {
  const body_ids = acnIds(acn.body, acn.bodyText), appendage_ids = acnIds(acn.app, acn.appText);
  if (!body_ids.length || !appendage_ids.length) { acn.msg = "Choose at least one body piece and one appendage piece."; acnDraw(); return; }
  acn.busy = true; acn.msg = "Looking for a ball and socket..."; acnDraw();
  try {
    const r = await api(`/api/products/${asst.product.id}/connections/solve`, { method: "POST", body: { body_ids, appendage_ids, plate: asst.plate || 1, radius_tolerance: acn.tol, match_facing: acn.face, twist_deg: acn.twist, limb_mode: acn.limb, save, name: save ? acn.name : null } });
    acn.solved = r; acn.msg = "";
    if (r.found && r.result.whole_objects_only) acnShow("solve", r.result.moved_ids, r.result.viewer_matrix); else acnHideShown("solve");
    if (save && r.saved) { acn.solved = null; acn.name = ""; acnHideShown("solve"); apiForget(); await asstRenderConnections(); acn.msg = `Saved "${r.saved.name}".`; }
  } catch (e) { acn.msg = e.message; acn.solved = null; acnHideShown("solve"); }
  acn.busy = false; acnDraw();
}

function acnToggleSaved(id) {
  const key = "c" + id, c = acn.saved.find((x) => x.id === id);
  if (acn.shown.has(key)) acnHideShown(key); else if (c && c.viewer_matrix) acnShow(key, c.moved_ids, c.viewer_matrix);
  acnDraw();
}
