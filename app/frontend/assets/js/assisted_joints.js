"use strict";
/* Assisted mode, slice 3a (+ the movement preview of slice 3b at the bottom): joint candidates between the parts of an object. Forge's detector proposes; the owner confirms, rejects or re-types each
   one. Decisions survive a re-run. Depends on assisted.js (the `asst` state) and viewer.js (SceneViewer.setJoints).
   The scores are heuristic ranks, NOT probabilities, and the thresholds were tuned on one real file; the panel says so. */

const ajt = { data: null, focus: null, busy: false, msg: "", kin: null, moveObj: null, root: null, values: {}, timer: null, moveMsg: "", between: [], bshow: {}, bvalues: {}, bsock: {}, btimer: null };

const AJT_KINDS = { revolute: "hinge / pin / axle", spherical: "ball and socket", contact: "touching, no motion" };

async function asstRenderJoints() {
  const box = document.getElementById("as-joints");
  if (!box) return;
  const m = asst.model && asst.model.model;
  if (!m) { box.innerHTML = ""; ajt.data = null; ajt.between = []; ajt.bshow = {}; ajt.bvalues = {}; ajt.bsock = {};
    if (asst.viewer) { asst.viewer.setJoints([], null); if (asst.viewer.clearAssembly) asst.viewer.clearAssembly(); } return; }
  try { ajt.data = await api(`/api/products/${asst.product.id}/joints`); }
  catch (e) { box.innerHTML = `<div class="panel"><span class="tag bad">${esc(e.message)}</span></div>`; return; }
  asstDrawJoints(); asstLoadMove();
}

function asstJointName(o) {
  const ob = asst.scene && asst.scene.objects.find((x) => x.object_id === o);
  return ob ? ob.name : `object ${o}`;
}

function asstDrawJoints() {
  const box = document.getElementById("as-joints"), d = ajt.data;
  if (!box || !d) return;
  const visible = d.joints.filter((j) => j.status !== "rejected" || ajt.showRejected);
  const c = d.counts;
  box.innerHTML = `<div class="panel"><h2>Joints between parts</h2>
    <p class="muted">Forge looks for hinges, pins, axles and ball joints between the parts <i>inside one object</i> (a slicer project keeps an articulated model as one object made of parts
      in their assembled positions), and for a ball and socket between <i>two separate objects</i> (a head printed apart that snaps onto the body; found by matching the ball's shape
      to the socket's). These are <b>candidates</b>: the score is a heuristic rank, not a probability, and the thresholds were tuned on a single real model.
      Confirm the ones that are real, reject the rest, and re-type any it guessed wrongly. Your decisions are kept when you search again. Parts are not clickable on their own yet;
      the coloured markers show where the contact was found (amber = undecided, green = confirmed).</p>
    <div class="toolbar"><button class="primary" id="aj-detect" ${ajt.busy ? "disabled" : ""}>${d.joints.length ? "Search again" : "Find joints"}</button>
      <span class="muted">${c.candidate} undecided, ${c.confirmed} confirmed, ${c.rejected} rejected</span>
      <label><input type="checkbox" id="aj-rej" ${ajt.showRejected ? "checked" : ""}> show rejected</label>
      <span id="aj-msg" class="muted">${esc(ajt.msg)}</span></div>
    ${d.stale_model ? '<div class="tag warn">the file changed since these were measured; open the model and check the objects, then search again</div>' : ""}
    ${visible.length ? `<table><thead><tr><th>Object</th><th>Between</th><th>Kind</th><th>Score</th><th>Fit</th><th>Decision</th></tr></thead><tbody>${visible.map(asstJointRow).join("")}</tbody></table>`
      : `<div class="muted">${d.joints.length ? "Everything found has been rejected." : "No joints searched for yet, or none found."}</div>`}
    <div id="aj-extra"></div><div id="aj-move"></div></div>`;
  document.getElementById("aj-detect").onclick = asstDetectJoints;
  document.getElementById("aj-rej").onchange = (e) => { ajt.showRejected = e.target.checked; asstDrawJoints(); };
  box.querySelectorAll("[data-jfocus]").forEach((r) => r.onclick = (e) => { if (e.target.closest("button,select")) return; ajt.focus = Number(r.dataset.jfocus); asstDrawJoints(); });
  box.querySelectorAll("[data-jstatus]").forEach((b) => b.onclick = () => asstDecideJoint(Number(b.dataset.jid), { status: b.dataset.jstatus }));
  box.querySelectorAll("[data-jkind]").forEach((s) => s.onchange = () => asstDecideJoint(Number(s.dataset.jkind), { owner_kind: s.value }));
  if (asst.viewer) asst.viewer.setJoints(d.joints.filter((j) => j.status !== "rejected" || ajt.showRejected), ajt.focus);
  asstDrawMove();
}

function asstJointRow(j) {
  const fit = j.kind === "spherical" || j.effective_kind === "spherical"
    ? `ball radii ${asstMm(j.radius_a_mm)} / ${asstMm(j.radius_b_mm)}` : `pin ${asstMm(Math.min(j.radius_a_mm, j.radius_b_mm))}, bore ${asstMm(Math.max(j.radius_a_mm, j.radius_b_mm))}`;
  const alts = (j.alternatives || []).map((a) => `${AJT_KINDS[a.kind] || a.kind} ${Math.round(a.confidence * 100)}`).join(", ");
  return `<tr class="${j.id === ajt.focus ? "cand sel" : "cand"}" data-jfocus="${j.id}" style="${j.status === "rejected" ? "opacity:.55" : ""}">
    <td>${j.is_between ? `ball on ${esc(asstJointName(j.object_id))}<br>socket in ${esc(asstJointName(j.object_b_id))}` : esc(asstJointName(j.object_id))}</td>
    <td>${j.is_between ? '<span class="muted">two separate objects</span>' : `${esc(j.part_a_name || j.part_a)}<br>${esc(j.part_b_name || j.part_b)}`}</td>
    <td><select data-jkind="${j.id}">${Object.entries(AJT_KINDS).filter(([k]) => !(j.is_between && k === "revolute")).map(([k, label]) => `<option value="${k}" ${k === j.effective_kind ? "selected" : ""}>${label}${k === j.kind ? " (detected)" : ""}</option>`).join("")}</select>
      ${j.owner_kind ? '<span class="tag">your correction</span>' : ""}${alts ? `<div class="muted">also possible: ${esc(alts)}</div>` : ""}</td>
    <td>${Math.round(j.confidence * 100)}${j.stale ? ' <span class="tag warn">old file</span>' : ""}${j.seen_in_last_run ? "" : ' <span class="tag" title="not found in the latest search; kept because you decided it">not seen again</span>'}</td>
    <td class="mono">${fit}${j.clearance_mm !== null && j.clearance_mm !== undefined ? `<br>gap ${asstMm(j.clearance_mm)}` : ""}</td>
    <td><span class="tag ${j.status === "confirmed" ? "ok" : j.status === "rejected" ? "bad" : "warn"}">${esc(j.status)}</span>
      <button data-jid="${j.id}" data-jstatus="confirmed" class="ghost">Confirm</button><button data-jid="${j.id}" data-jstatus="rejected" class="ghost">Reject</button>
      ${j.status !== "candidate" ? `<button data-jid="${j.id}" data-jstatus="candidate" class="ghost">Undo</button>` : ""}</td></tr>`;
}

function asstMm(v) { return v === null || v === undefined ? "-" : `${Math.round(v * 100) / 100} mm`; }

async function asstDetectJoints() {
  ajt.busy = true; ajt.msg = "Searching (a few seconds for a big model)...";
  asstDrawJoints();
  try {
    const out = await api(`/api/products/${asst.product.id}/joints/detect`, { method: "POST", body: {} });
    ajt.data = out; ajt.between = out.between_objects; ajt.busy = false; asstLoadMove();
    const sk = (out.skipped || []).map((s) => `${s.name || "object " + s.object_id}: ${s.reason}`);
    ajt.msg = `${out.found} found.`;
    asstDrawJoints();
    const extra = [...(out.warnings || []), ...sk];
    if (extra.length) document.getElementById("aj-extra").innerHTML = `<div class="muted" style="margin-top:8px">${extra.map((x) => esc(x)).join("<br>")}</div>`;
  } catch (e) { ajt.busy = false; ajt.msg = ""; asstDrawJoints(); document.getElementById("aj-msg").innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; }
}

async function asstDecideJoint(id, body) {
  try {
    await api(`/api/joints/${id}`, { method: "PATCH", body });
    ajt.data = await api(`/api/products/${asst.product.id}/joints`);
    asstDrawJoints(); asstLoadMove();
  } catch (e) { document.getElementById("aj-msg").innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; }
}


/* ---- Movement preview (slice 3b) ----
   Uses only CONFIRMED joints. A kinematic picture: hinges turn about their measured axis, ball joints about their centre (three angles), touching joints are rigid.
   No range limits, no collision checks, not physics. The sliders go to +-180 degrees unless the owner sets a range on a joint (D45). */

async function asstLoadMove() {
  if (!asst.product || !(asst.model && asst.model.model)) { ajt.kin = null; asstDrawMove(); return; }
  try { ajt.kin = await api(`/api/products/${asst.product.id}/kinematics`); }
  catch (e) { ajt.kin = null; ajt.moveMsg = e.message; }
  try { ajt.poses = (await api(`/api/products/${asst.product.id}/poses`)).poses; } catch (e) { ajt.poses = []; }
  asstSyncBetween();
  const ob = ajt.kin && ajt.kin.objects;
  if (!ob || !ob.length) { ajt.moveObj = null; ajt.values = {}; if (asst.viewer) asst.viewer.clearPose(); asstDrawMove(); asstResendBetween(); return; }
  if (!ob.some((o) => o.object_id === ajt.moveObj)) { ajt.moveObj = ob[0].object_id; ajt.root = null; ajt.values = {}; if (asst.viewer) asst.viewer.clearPose(); }
  const cur = ob.find((o) => o.object_id === ajt.moveObj);
  if (ajt.root !== null && !(String(ajt.root) in cur.part_names)) ajt.root = null;
  const live = new Set(ob.find((o) => o.object_id === ajt.moveObj).groups.flatMap((g) => g.tree.map((t) => t.joint_id)));
  for (const k of Object.keys(ajt.values)) if (!live.has(Number(k))) delete ajt.values[k];
  asstDrawMove();
  if (Object.keys(ajt.values).length) asstSendPose();
  asstResendBetween();
}

function asstMoveObject() { return ajt.kin && ajt.kin.objects.find((o) => o.object_id === ajt.moveObj); }

function asstDrawMove() {
  const box = document.getElementById("aj-move");
  if (!box) return;
  const ob = asstMoveObject();
  if (!ob) {
    box.innerHTML = `<h3 style="margin-top:14px">Movement preview</h3><div class="muted">${esc(ajt.moveMsg) || "No joint inside a single object is confirmed yet; confirm one above to move that object's parts."}</div>${asstBetweenHtml()}`;
    asstBindLimits(box); asstBindBetween(box);
    return;
  }
  const can = asst.viewer && asst.viewer.canPose(ob.object_id);
  const objs = ajt.kin.objects, parts = Object.entries(ob.part_names);
  const root = ajt.root !== null ? ajt.root : ob.root;
  const tree = ob.groups.flatMap((g) => g.tree);
  const val = (id, k) => { const v = ajt.values[id]; return Array.isArray(v) ? v[k] : v || 0; };
  const row = (t) => {
    const nm = (id) => esc(ob.part_names[id] || id);
    if (t.state === "no_axis") return `<tr><td>${nm(t.parent)} &rarr; ${nm(t.child)}</td><td class="muted" colspan="3">typed as a hinge but no axis was measured (only the detector's hinge guesses have one); treated as rigid</td></tr>`;
    if (t.state === "rigid") return `<tr><td>${nm(t.parent)} &rarr; ${nm(t.child)}</td><td class="muted" colspan="3">touching, moves with ${nm(t.parent)}</td></tr>`;
    const lo = t.limit ? t.limit[0] : -180, hi = t.limit ? t.limit[1] : 180;
    const sl = (k, label) => `<label style="display:inline-flex;gap:6px;align-items:center">${label}<input type="range" min="${lo}" max="${hi}" step="1" value="${val(t.joint_id, k)}" data-mj="${t.joint_id}" data-mk="${t.kind === "spherical" ? k : -1}" style="width:150px"><span class="mono" data-mv="${t.joint_id}:${k}">${val(t.joint_id, k)}&deg;</span></label>`;
    return `<tr><td>${nm(t.parent)} &rarr; ${nm(t.child)}<div class="muted">${t.kind === "spherical" ? "ball and socket" : "hinge / pin / axle"}</div></td><td>${t.kind === "spherical" ? sl(0, "x") + " " + sl(1, "y") + " " + sl(2, "z") : sl(0, "angle")}</td>
      <td class="mono"><input type="number" step="1" placeholder="-180" value="${t.limit ? t.limit[0] : ""}" data-jl="${t.joint_id}:min" style="width:70px"> to
        <input type="number" step="1" placeholder="180" value="${t.limit ? t.limit[1] : ""}" data-jl="${t.joint_id}:max" style="width:70px">&deg;
        ${t.limit ? `<button class="ghost" data-jlclear="${t.joint_id}">no limit</button>` : ""}</td></tr>`;
  };
  box.innerHTML = `<h3 style="margin-top:14px">Movement preview</h3>
    <p class="muted">Built from the joints you confirmed. It shows <i>how the parts could turn</i>: Forge does not know the real range of motion, so the sliders go to &plusmn;180&deg;
      until you type a range for a joint (the file's own position is 0&deg;); no collision checks, and it is not a physics simulation.</p>
    <div class="toolbar">${objs.length > 1 ? `<label>Object <select id="aj-mobj">${objs.map((o) => `<option value="${o.object_id}" ${o.object_id === ob.object_id ? "selected" : ""}>${esc(asstJointName(o.object_id))}</option>`).join("")}</select></label>` : ""}
      <label>Fixed part (the others move relative to it) <select id="aj-mroot">${parts.map(([id, n]) => `<option value="${id}" ${Number(id) === root ? "selected" : ""}>${esc(n)}</option>`).join("")}</select></label>
      <button class="ghost" id="aj-mreset">Reset pose</button><span class="muted">${ob.dof} degree(s) of freedom</span><span id="aj-mmsg" class="muted"></span></div>
    ${can ? "" : '<div class="tag warn">this model was too big for the viewer to keep its parts separately, so the picture cannot move; the numbers are still computed</div>'}
    ${(ob.warnings || []).map((w) => `<div class="muted">${esc(w)}</div>`).join("")}
    <table><thead><tr><th>Joint (fixed side &rarr; moving side)</th><th>Pose</th><th>Range you allow</th></tr></thead><tbody>${tree.map(row).join("")}</tbody></table>
    <h3 style="margin-top:14px">Saved poses</h3>
    <p class="muted">Name the pose you have set with the sliders and keep it (the render scene will reuse it). A pose is held inside the ranges above. One whose joints are no longer confirmed shows as old.</p>
    <div class="toolbar"><input id="aj-pname" placeholder="Pose name, e.g. Sitting" maxlength="120"><button id="aj-psave">Save pose</button><span id="aj-pmsg" class="muted"></span></div>
    <table><tbody>${(ajt.poses || []).filter((q) => q.object_id === ob.object_id).map((q) => `<tr><td>${esc(q.name)}${q.stale ? ' <span class="tag warn">old: its joints changed</span>' : ""}</td>
      <td><button class="ghost" data-pa="${q.id}" ${q.stale ? "disabled" : ""}>Apply</button> <button class="ghost" data-pd="${q.id}">Delete</button></td></tr>`).join("") || '<tr><td class="muted">None saved for this object.</td></tr>'}</tbody></table>${asstBetweenHtml()}`;
  const o = document.getElementById("aj-mobj");
  if (o) o.onchange = () => { ajt.moveObj = Number(o.value); ajt.root = null; ajt.values = {}; if (asst.viewer) asst.viewer.clearPose(); asstDrawMove(); };
  asstBindLimits(box); asstBindBetween(box);
  document.getElementById("aj-psave").onclick = async () => {
    const name = document.getElementById("aj-pname").value.trim(), m = document.getElementById("aj-pmsg");
    if (!name) { m.innerHTML = '<span class="tag bad">give the pose a name</span>'; return; }
    try {
      await api(`/api/products/${asst.product.id}/poses`, { method: "PUT", body: { object_id: ob.object_id, name, root_part: ajt.root, values: ajt.values } });
      ajt.poses = (await api(`/api/products/${asst.product.id}/poses`)).poses; asstDrawMove();
    } catch (e) { m.innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; }
  };
  box.querySelectorAll("[data-pa]").forEach((b) => b.onclick = () => {
    const q = ajt.poses.find((x) => x.id === Number(b.dataset.pa)); if (!q) return;
    ajt.values = {}; for (const [k, v] of Object.entries(q.values)) ajt.values[Number(k)] = v;
    ajt.root = q.root_part; asstSendPose(true);
  });
  box.querySelectorAll("[data-pd]").forEach((b) => b.onclick = async () => {
    try { ajt.poses = (await api(`/api/poses/${b.dataset.pd}`, { method: "DELETE" })).poses; asstDrawMove(); } catch (e) { /* shown by the next redraw */ }
  });
  document.getElementById("aj-mroot").onchange = (e) => { ajt.root = Number(e.target.value); asstSendPose(true); };
  document.getElementById("aj-mreset").onclick = () => { ajt.values = {}; if (asst.viewer) asst.viewer.clearPose(); asstDrawMove(); };
  box.querySelectorAll("input[data-mj]").forEach((i) => i.oninput = () => {
    const id = Number(i.dataset.mj), k = Number(i.dataset.mk), v = Number(i.value);
    if (k < 0) ajt.values[id] = v;
    else { const a = Array.isArray(ajt.values[id]) ? ajt.values[id].slice() : [0, 0, 0]; a[k] = v; ajt.values[id] = a; }
    const lab = box.querySelector(`[data-mv="${id}:${k < 0 ? 0 : k}"]`); if (lab) lab.innerHTML = `${v}&deg;`;
    clearTimeout(ajt.timer); ajt.timer = setTimeout(() => asstSendPose(false), 40);
  });
}

async function asstSendPose(redraw) {
  const ob = asstMoveObject(); if (!ob) return;
  try {
    const r = await api(`/api/products/${asst.product.id}/kinematics/pose`, { method: "POST", body: { object_id: ob.object_id, root_part: ajt.root, values: ajt.values } });
    const parents = {}; for (const g of r.groups) for (const t of g.tree) parents[t.joint_id] = t.parent;
    ob.groups = r.groups; ob.root = r.root; ob.dof = r.dof; ob.warnings = r.warnings;
    const m = document.getElementById("aj-mmsg");
    if (r.clamped && r.clamped.length) {
      for (const c of r.clamped) ajt.values[c.joint_id] = c.used;
      if (m) m.innerHTML = '<span class="tag warn">held inside your range</span>'; redraw = true;
    } else if (m) m.innerHTML = "";
    if (asst.viewer) asst.viewer.setPose(ob.object_id, r.matrices, parents);
    if (redraw) asstDrawMove();
  } catch (e) { const m = document.getElementById("aj-mmsg"); if (m) m.innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; }
}


function asstBindLimits(box) {
  box.querySelectorAll("input[data-jl]").forEach((i) => i.onchange = () => {
    if (i.value === "") return;
    const [id, which] = i.dataset.jl.split(":");
    asstDecideJoint(Number(id), which === "min" ? { limit_min_deg: Number(i.value) } : { limit_max_deg: Number(i.value) });
  });
  box.querySelectorAll("[data-jlclear]").forEach((b) => b.onclick = () => asstDecideJoint(Number(b.dataset.jlclear), { clear_limits: true }));
}


/* ---- Separate objects joined by a ball and socket (D71) ----
   The socket's object is printed apart from the ball's. Showing it assembled moves ONLY the picture: the socket piece goes onto the ball (as printed, or turned so the
   socket mouth faces the ball's stem) and can be turned about the ball centre by three angles in the PLATE's fixed x, y, z axes. The ball's object stays where the plate has it. */

function asstBetweenHtml() {
  const bs = (ajt.kin && ajt.kin.between) || [];
  if (!bs.length) return "";
  const row = (b) => {
    const on = !!ajt.bshow[b.joint_id], v = ajt.bvalues[b.joint_id] || [0, 0, 0], lo = b.limit ? b.limit[0] : -180, hi = b.limit ? b.limit[1] : 180;
    const sl = (k, label) => `<label style="display:inline-flex;gap:6px;align-items:center">${label}<input type="range" min="${lo}" max="${hi}" step="1" value="${v[k]}" data-bj="${b.joint_id}" data-bk="${k}" style="width:150px"><span class="mono" data-bv="${b.joint_id}:${k}">${v[k]}&deg;</span></label>`;
    const mis = b.misalign_deg === null || b.misalign_deg === undefined ? "" : `<div class="muted">As printed, the socket's open side and the ball's stem point ${Math.round(b.misalign_deg)}&deg; apart.</div>`;
    return `<div class="panel" style="margin-top:8px"><b>${esc(b.socket_name || "socket piece")}</b> on the ball of <b>${esc(b.ball_name || "ball piece")}</b>
      <span class="muted">(${b.kind === "contact" ? "fixed" : "ball and socket"})</span>${mis}
      ${b.kind === "contact" ? '<div class="muted">Linked (fixed): the piece is only moved onto the ball, never turned automatically.</div>' : `<div class="toolbar"><label><input type="radio" name="ab-${b.joint_id}" value="printed" data-ba="${b.joint_id}" ${b.assembly === "printed" ? "checked" : ""}> as printed (only moved onto the ball)</label>
        <label><input type="radio" name="ab-${b.joint_id}" value="aligned" data-ba="${b.joint_id}" ${b.assembly === "aligned" ? "checked" : ""}> turned so the socket mouth faces the stem</label></div>`}
      <div class="toolbar"><button class="ghost" data-bshow="${b.joint_id}">${on ? "Back to the plate layout" : "Show assembled"}</button><span id="ab-msg-${b.joint_id}" class="muted"></span></div>
      ${b.state === "driven" ? `<div class="toolbar">${sl(0, "x")} ${sl(1, "y")} ${sl(2, "z")}
        <span class="mono">range <input type="number" step="1" placeholder="-180" value="${b.limit ? b.limit[0] : ""}" data-jl="${b.joint_id}:min" style="width:70px"> to
        <input type="number" step="1" placeholder="180" value="${b.limit ? b.limit[1] : ""}" data-jl="${b.joint_id}:max" style="width:70px">&deg;
        ${b.limit ? `<button class="ghost" data-jlclear="${b.joint_id}">no limit</button>` : ""}</span></div>` : '<div class="muted">Typed as fixed, so it only sits on the ball.</div>'}</div>`;
  };
  return `<h3 style="margin-top:14px">Separate objects joined by a ball and socket</h3>
    <p class="muted">Orientation about the neck is not something the shapes can tell (a ball is round), so the picture is a guide, not a fit check. The angles turn the socket piece about the ball
      centre in the plate's own x, y and z axes (not along the neck); 0 is the assembled position. No collision checks. Only the picture changes, never your file.</p>${bs.map(row).join("")}`;
}

function asstBindBetween(box) {
  box.querySelectorAll("[data-bshow]").forEach((b) => b.onclick = () => {
    const id = Number(b.dataset.bshow), info = ((ajt.kin && ajt.kin.between) || []).find((x) => x.joint_id === id);
    if (!info) return;
    if (ajt.bshow[id]) { ajt.bshow[id] = false; ajt.bvalues[id] = [0, 0, 0]; if (asst.viewer) asst.viewer.setAssembly(info.socket_object, null); asstDrawMove(); return; }
    ajt.bshow[id] = true; ajt.bsock[id] = info.socket_object; asstSendBetween(id, true);
  });
  box.querySelectorAll("input[data-ba]").forEach((r) => r.onchange = async () => {
    const id = Number(r.dataset.ba);
    try {
      await api(`/api/joints/${id}`, { method: "PATCH", body: { assembly: r.value } });
      ajt.data = await api(`/api/products/${asst.product.id}/joints`);
      asstDrawJoints(); await asstLoadMove();
    } catch (e) { const m = document.getElementById(`ab-msg-${id}`); if (m) m.innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; }
  });
  box.querySelectorAll("input[data-bj]").forEach((i) => i.oninput = () => {
    const id = Number(i.dataset.bj), k = Number(i.dataset.bk), info = ((ajt.kin && ajt.kin.between) || []).find((x) => x.joint_id === id);
    if (!info) return;
    const a = (ajt.bvalues[id] || [0, 0, 0]).slice(); a[k] = Number(i.value); ajt.bvalues[id] = a;
    ajt.bshow[id] = true; ajt.bsock[id] = info.socket_object;
    const lab = box.querySelector(`[data-bv="${id}:${k}"]`); if (lab) lab.innerHTML = `${a[k]}&deg;`;
    clearTimeout(ajt.btimer); ajt.btimer = setTimeout(() => asstSendBetween(id, false), 40);
  });
}

async function asstSendBetween(id, redraw) {
  const m = () => document.getElementById(`ab-msg-${id}`);
  try {
    const r = await api(`/api/products/${asst.product.id}/kinematics/pose-between`, { method: "POST", body: { joint_id: id, angles: ajt.bvalues[id] || [0, 0, 0] } });
    ajt.bsock[id] = r.socket_object;
    if (r.clamped && r.clamped.length) { ajt.bvalues[id] = r.angles_used; redraw = true; }
    if (asst.viewer) asst.viewer.setAssembly(r.socket_object, r.matrix);
    if (redraw) { asstDrawMove(); if (r.clamped && r.clamped.length && m()) m().innerHTML = '<span class="tag warn">held inside your range</span>'; }
  } catch (e) { if (m()) m().innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; }
}

function asstResendBetween() { for (const id of Object.keys(ajt.bshow)) if (ajt.bshow[id]) asstSendBetween(Number(id), true); }

function asstSyncBetween() {
  const live = new Set(((ajt.kin && ajt.kin.between) || []).map((b) => b.joint_id));
  for (const id of Object.keys(ajt.bsock)) {
    if (live.has(Number(id))) continue;
    if (asst.viewer && ajt.bsock[id] !== undefined) asst.viewer.setAssembly(ajt.bsock[id], null);
    delete ajt.bshow[id]; delete ajt.bvalues[id]; delete ajt.bsock[id];
  }
}
