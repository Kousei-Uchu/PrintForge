"use strict";
/* Assisted mode, render scene part 2 (0.32.0, D63): read the cameras (and optionally the pose) you set up in Blender, then render one image per
   variant with Blender Cycles. Depends on assisted.js (the `asst` state) and assisted_scene.js (the shared Blender job status). */

const arn = { data: null, job: { state: "idle" }, variants: null, camera: "", pose: "", width: "", height: "", samples: "", background: "white", look: false, poseName: "", msg: "", timer: null };

async function asstRenderRenders() {
  const box = document.getElementById("as-renders");
  if (!box) return;
  const d = asst.model;
  if (!d || !d.model) { box.innerHTML = ""; arn.data = null; return; }
  try {
    [arn.data, arn.job] = await Promise.all([api(`/api/products/${asst.product.id}/renders`), api(`/api/products/${asst.product.id}/render-scene`).then((r) => ({ build: r.build, scene: r.scene }))]);
  } catch (e) { box.innerHTML = `<div class="panel"><span class="tag bad">${esc(e.message)}</span></div>`; return; }
  if (arn.variants === null) arn.variants = new Set(d.variants.map((v) => v.id));
  arnDraw();
  if (arn.job.build.state === "running" && arn.job.build.kind !== "build") arnPoll();
}

function arnDraw() {
  const box = document.getElementById("as-renders");
  const d = asst.model, o = arn.data, b = arn.job.build, sc = arn.job.scene;
  const running = b.state === "running";
  const mine = b.kind === "read_back" || b.kind === "render";
  const noScene = !sc.exists;
  const camRows = o.cameras.map((c) => `<tr><td>${esc(c.name)}</td><td>${c.kind === "ORTHO" ? "orthographic" : esc(c.lens_mm) + " mm lens"}</td><td>${esc(c.resolution_x)} x ${esc(c.resolution_y)}</td>
      <td class="muted mono">${c.location.map((x) => Math.round(x * 10) / 10).join(", ")}</td></tr>`).join("");
  const gallery = o.renders.map((r) => `<div class="render-card"><a href="/api/products/${asst.product.id}/renders/${encodeURIComponent(r.file)}" target="_blank">
      ${r.present ? `<img loading="lazy" decoding="async" alt="" src="/api/products/${asst.product.id}/renders/${encodeURIComponent(r.file)}">` : '<div class="muted">file missing</div>'}</a>
      <div><b>${esc(r.variant_title)}</b></div><div class="muted">${esc(r.camera)}, ${r.pose ? "pose " + esc(r.pose) : "rest pose"}${r.printed_look ? ", layer lines (" + esc(r.printed_look.layers) + " layers)" : ""}<br>${esc(r.width)} x ${esc(r.height)}, ${esc(r.samples)} samples, ${esc(r.seconds)} s on ${esc(r.device)}
        ${r.scene_out_of_date ? '<br><span class="tag warn">scene was older than the model</span>' : ""}</div>
      <button data-rdel="${esc(r.file)}">Delete</button></div>`).join("");
  const warn = (b.state === "done" && mine && b.result && b.result.warnings && b.result.warnings.length) ? `<details open><summary>${b.result.warnings.length} note(s)</summary><ul>${b.result.warnings.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></details>` : "";
  const doneNote = b.state === "done" && b.kind === "read_back" ? `<span class="tag ok">Read ${b.result.cameras.length} camera(s)${b.result.pose ? ` and saved pose "${esc(b.result.pose.name)}"` : ""}</span>`
    : b.state === "done" && b.kind === "render" ? `<span class="tag ok">Rendered ${b.result.images.length} image(s) on ${esc(b.result.device)}</span>` : "";
  box.innerHTML = `<div class="panel"><h2>Poses, cameras and renders</h2>
    <p class="muted">In Blender (use Open in Blender above): add a camera and place it, turn the joints to a pose if you want one, then save the file and read it back here. Forge keeps the
      cameras by name and, if you give a pose name, saves the joints' values as a pose you can also use in the movement preview. Then render: one image per variant, with the variant's filaments, in
      Blender Cycles with the denoiser, on a plain studio set-up. Without a camera Forge uses a three-quarter view framed on the model. Renders are kept in Forge's data folder and are not uploaded anywhere.
      Cycles on a CPU can take minutes per image at the default size; start small to check the framing. "Printed look" adds layer lines from the layer heights your last slice of this product saved; it is a shading effect, the outline stays smooth, and it needs the scene to have been built with this version.</p>
    <div class="toolbar"><input id="arn-posename" placeholder="save the pose in the scene as... (optional)" value="${esc(arn.poseName)}" style="width:260px">
      <button id="arn-read" ${running || noScene ? "disabled" : ""} title="${noScene ? "build the scene first" : "reads the last saved .blend"}">Read cameras and pose from Blender</button>
      ${running && mine ? `<span class="tag">${esc(b.step || "working")}</span>` : doneNote}</div>
    ${b.state === "failed" && mine ? `<div class="tag bad" style="white-space:normal">${esc(b.error)}</div>` : ""}
    ${o.cameras.length ? `<table><thead><tr><th>Camera</th><th>Lens</th><th>Picture size</th><th>Position (mm)</th></tr></thead><tbody>${camRows}</tbody></table>` : '<div class="muted">No cameras read yet.</div>'}
    <h3>Render</h3>
    <div class="toolbar">${d.variants.map((v) => `<label style="margin-right:8px"><input type="checkbox" data-rvar="${v.id}" ${arn.variants.has(v.id) ? "checked" : ""}> ${esc(v.title || "variant " + v.id)}</label>`).join("")}
      ${d.variants.length ? "" : '<span class="muted">This product has no variants: the slots\' placeholder filaments are used.</span>'}</div>
    <div class="toolbar"><label>Camera <select id="arn-camera"><option value="">Automatic three-quarter view</option>${o.cameras.map((c) => `<option value="${c.id}" ${String(c.id) === String(arn.camera) ? "selected" : ""}>${esc(c.name)}</option>`).join("")}</select></label>
      <label>Pose <select id="arn-pose"><option value="">Rest pose</option>${o.pose_names.map((n) => `<option ${n === arn.pose ? "selected" : ""}>${esc(n)}</option>`).join("")}</select></label>
      <label>Width <input id="arn-w" type="number" min="64" max="8192" placeholder="${o.defaults.width}" value="${esc(arn.width)}" style="width:80px"></label>
      <label>Height <input id="arn-h" type="number" min="64" max="8192" placeholder="${o.defaults.height}" value="${esc(arn.height)}" style="width:80px"></label>
      <label>Samples <input id="arn-s" type="number" min="1" max="4096" placeholder="${o.defaults.samples}" value="${esc(arn.samples)}" style="width:70px"></label>
      <label>Background <select id="arn-bg"><option value="white">White</option><option value="transparent" ${arn.background === "transparent" ? "selected" : ""}>Transparent</option></select></label>
      <label title="adds layer lines from the layer heights saved by the product's latest slice"><input type="checkbox" id="arn-look" ${arn.look ? "checked" : ""}> Printed look (layer lines)</label>
      <button class="primary" id="arn-render" ${running || noScene ? "disabled" : ""}>Render</button>
      ${running && b.kind === "render" ? `<span class="tag">${esc(b.step || "working")}</span>` : ""}${arn.msg}</div>
    <div class="muted">Empty size and samples use the defaults from config.yaml (render section). Choosing a camera uses its picture size from Blender unless you type one.</div>
    ${warn}
    <div class="render-grid">${gallery || '<div class="muted">No renders yet.</div>'}</div></div>`;
  document.getElementById("arn-posename").oninput = (e) => { arn.poseName = e.target.value; };
  box.querySelectorAll("[data-rvar]").forEach((c) => c.onchange = () => { const id = Number(c.dataset.rvar); if (c.checked) arn.variants.add(id); else arn.variants.delete(id); });
  const bind = (id, key) => document.getElementById(id).onchange = (e) => { arn[key] = e.target.value; };
  bind("arn-camera", "camera"); bind("arn-pose", "pose"); bind("arn-w", "width"); bind("arn-h", "height"); bind("arn-s", "samples"); bind("arn-bg", "background");
  document.getElementById("arn-look").onchange = (e) => { arn.look = e.target.checked; };
  document.getElementById("arn-read").onclick = arnRead;
  document.getElementById("arn-render").onclick = arnRender;
  box.querySelectorAll("[data-rdel]").forEach((b2) => b2.onclick = () => arnDelete(b2.dataset.rdel));
}

async function arnStart(url, body) {
  arn.msg = "";
  try { await api(url, { method: "POST", body }); arn.job.build = { state: "running", kind: url.endsWith("read-back") ? "read_back" : "render", step: "starting" }; arnDraw(); arnPoll(); }
  catch (e) { arn.msg = `<span class="tag bad">${esc(e.message)}</span>`; arnDraw(); }
}

function arnRead() { arnStart(`/api/products/${asst.product.id}/render-scene/read-back`, { pose_name: arn.poseName.trim() || null }); }

function arnRender() {
  const num = (v) => (v === "" ? null : Number(v));
  arnStart(`/api/products/${asst.product.id}/renders`, { variant_ids: [...arn.variants], camera_id: arn.camera ? Number(arn.camera) : null, pose: arn.pose || null,
    width: num(arn.width), height: num(arn.height), samples: num(arn.samples), background: arn.background, printed_look: arn.look });
}

async function arnDelete(file) {
  try { await api(`/api/products/${asst.product.id}/renders/${encodeURIComponent(file)}`, { method: "DELETE" }); } catch (e) { arn.msg = `<span class="tag bad">${esc(e.message)}</span>`; }
  asstRenderRenders();
}

function arnPoll() {
  clearTimeout(arn.timer);
  arn.timer = setTimeout(async () => {
    if (!document.getElementById("as-renders")) return;
    await asstRenderRenders();
  }, 2000);
}
