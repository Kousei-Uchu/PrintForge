"use strict";
/* The guided flow's JointLab steps: solve in the background, pose and light, then render the exported scenes. */

let asstSent = null;          // the last file sent: { key, url: promise }. Sending a file also shows it in every open viewer.

function asstSendToJointlab() {
  const product = asst.product.id, asset = asst.asset.asset_id, key = `${product}:${asset}`;
  if (asstSent?.key !== key) {
    const url = api(`/api/assisted/products/${product}/jointlab`, { method: "POST", body: { asset_id: asset } }).then((r) => r.url);
    const sent = asstSent = { key, url };
    url.catch(() => { if (asstSent === sent) asstSent = null; });     // a failure can be tried again
  }
  return asstSent.url;
}

async function asstStepPose() {
  const box = document.getElementById("as-step");
  box.innerHTML = `<div class="as-chosen"><div><div class="muted">Product</div><b>${esc(asst.product.title)}</b></div><span class="spacer"></span><button class="ghost" id="as-back">Back</button></div>
    <h2>Pose and light</h2><p class="muted" id="as-slice-line" role="status"></p><p class="muted" id="as-pose-note">Sending the file to JointLab…</p>
    <iframe id="as-pose" title="Posing" allow="xr-spatial-tracking; fullscreen; camera" style="width:100%;height:75vh;border:0"></iframe>
    <p class="muted">Press <b>Export scene</b> once for each picture you want, then carry on.</p>
    <div class="as-actions"><button class="ghost" id="as-pose-skip">Skip posing for now</button><button class="primary" id="as-pose-next">Next</button></div>`;
  document.getElementById("as-back").onclick = () => asstSetStep("slice");
  document.getElementById("as-pose-skip").onclick = () => asstSkipPosing().catch(laterError);
  document.getElementById("as-pose-next").onclick = () => asstSetStep("render");
  const note = document.getElementById("as-pose-note");
  asstSliceStatus(document.getElementById("as-slice-line"));
  try {
    const url = await asstSendToJointlab();
    if (!note.isConnected) return;
    note.textContent = "";
    document.getElementById("as-pose").src = url;
  } catch (e) { note.textContent = e.message; }
}

/* The renders list is newest first, so the first one seen for each variant is the latest. */
function latestPerVariant(renders, scene) {
  const seen = new Map();
  for (const r of renders) if (r.name.split("|")[0] === scene && !seen.has(r.name)) seen.set(r.name, r);
  return [...seen.values()];
}

/* Listed on the render step. Preview uses few samples so it is quick. */
async function asstPosedScenes(list) {
  if (!list.isConnected) return;
  try {
    const [scenes, renders] = await Promise.all([api(`/api/assisted/products/${asst.product.id}/jointlab/scenes`), api("/api/jointlab/renders")]);
    list.innerHTML = scenes.map((name, i) => {
      const r = latestPerVariant(renders, name);
      return `<div class="card"><b>Pose ${scenes.length - i}</b>
        <button data-render="${esc(name)}" data-samples="32">Preview one</button> <button data-render="${esc(name)}" data-samples="128">Render every variant</button> <button class="ghost" data-remove="${esc(name)}">Remove pose</button>
        ${r.map((x) => `<p><b>${esc(x.name.split("|")[1] || "")}</b> <span class="muted">${esc(x.error || (x.state === "done" ? "" : x.state || ""))}</span></p>` + (x.state === "done" ? `<img src="/api/jointlab/renders/${esc(x.id)}/image" alt="${esc(x.name.split("|")[1] || "render")}" style="display:block;max-width:100%">` : "")).join("")}</div>`;
    }).join("") || '<p class="muted">No poses yet. Go back to Pose and press Export scene.</p>';
    if (scenes.length) list.insertAdjacentHTML("afterbegin", `<p><button class="primary" data-all>Render all ${scenes.length} pose(s), every variant</button>
      <a href="/api/assisted/products/${asst.product.id}/jointlab/pose-file" download>Download pose file</a></p>`);
    const all = list.querySelector("[data-all]");
    if (all) all.onclick = async () => {
      try { await api(`/api/assisted/products/${asst.product.id}/jointlab/render-all`, { method: "POST", body: { samples: 128 } }); }
      catch (e) { all.insertAdjacentHTML("afterend", ` <span class="tag bad">${esc(e.message)}</span>`); }
    };
    list.querySelectorAll("[data-remove]").forEach((b) => b.onclick = async () => {
      if (b.dataset.sure !== "1") { b.dataset.sure = "1"; b.textContent = "Press again to remove"; return; }
      try {
        await api(`/api/assisted/products/${asst.product.id}/jointlab/scenes/${encodeURIComponent(b.dataset.remove)}`, { method: "DELETE" });
        b.closest(".card").remove();
      } catch (e) { b.insertAdjacentHTML("afterend", ` <span class="tag bad">${esc(e.message)}</span>`); }
    });
    list.querySelectorAll("[data-render]").forEach((b) => b.onclick = async () => {
      try {
        const out = await api(`/api/assisted/products/${asst.product.id}/jointlab/scenes/${encodeURIComponent(b.dataset.render)}/render`,
          { method: "POST", body: { samples: Number(b.dataset.samples), preview: b.dataset.samples === "32" } });
        if (out.warnings.length) b.insertAdjacentHTML("afterend", `<p class="muted">${out.warnings.map(esc).join("<br>")}</p>`);
      }
      catch (e) { b.insertAdjacentHTML("afterend", ` <span class="tag bad">${esc(e.message)}</span>`); }
    });
  } catch (e) { list.textContent = e.message; }
  setTimeout(() => asstPosedScenes(list), 4000);
}

/* The slice runs while the person poses, so its progress is one line at the top of the Pose and Render steps. */
async function asstSliceStatus(line) {
  if (!line.isConnected || !asst.slice || asst.slice.product !== asst.product?.id) return;
  let again = true;
  try {
    const job = await api(`/api/slicing/jobs/${asst.slice.job}`);
    again = !["completed", "failed", "cancelled"].includes(job.status);
    if (job.status === "completed") {
      line.innerHTML = `<span class="tag ok">Sliced</span> ${job.print_time_seconds ? `Print time ${esc(fmtDuration(job.print_time_seconds))}.` : ""} ${job.filament_grams ? `Filament ${Number(job.filament_grams).toFixed(1)} g.` : ""}`;
    } else if (again) line.textContent = `Slicing in the background… (${job.status})`;
    else line.innerHTML = `<span class="tag bad">Slice ${esc(job.status)}</span> ${esc(job.error || "")} <button class="ghost" data-reslice>Back to Slice</button>`;
    const back = line.querySelector("[data-reslice]");
    if (back) back.onclick = () => asstSetStep("slice");
  } catch (e) { line.textContent = e.message; }
  if (again) setTimeout(() => asstSliceStatus(line), 1500);
}
