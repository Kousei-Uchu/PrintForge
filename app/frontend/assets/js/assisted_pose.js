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
    <h2>Pose and light</h2><p class="muted" id="as-pose-note">Sending the file to JointLab…</p>
    <iframe id="as-pose" title="Posing" allow="xr-spatial-tracking; fullscreen; camera" style="width:100%;height:75vh;border:0"></iframe>
    <p class="muted">Press <b>Export scene</b> once for each picture you want, then carry on.</p>
    <div class="as-actions"><button class="primary" id="as-pose-next">Next</button></div>`;
  document.getElementById("as-back").onclick = () => asstSetStep("slice");
  document.getElementById("as-pose-next").onclick = () => asstSetStep("render");
  const note = document.getElementById("as-pose-note");
  try {
    const url = await asstSendToJointlab();
    if (!note.isConnected) return;
    note.textContent = "";
    document.getElementById("as-pose").src = url;
  } catch (e) { note.textContent = e.message; }
}

/* Listed on the render step. Preview uses few samples so it is quick. */
async function asstPosedScenes(list) {
  if (!list.isConnected) return;
  try {
    const [scenes, renders] = await Promise.all([api(`/api/assisted/products/${asst.product.id}/jointlab/scenes`), api("/api/jointlab/renders")]);
    list.innerHTML = scenes.map((name, i) => {
      const r = renders.filter((x) => x.name === name);
      return `<div class="card"><b>Picture ${scenes.length - i}</b>
        <button data-render="${esc(name)}" data-samples="32">Preview</button> <button data-render="${esc(name)}" data-samples="128">Render</button>
        ${r.map((x) => x.state === "done" ? `<img src="/api/jointlab/renders/${esc(x.id)}/image" alt="render" style="display:block;max-width:100%">` : `<p class="muted">${esc(x.error || x.state || "")}</p>`).join("")}</div>`;
    }).join("") || '<p class="muted">No scenes yet. Go back to Pose and press Export scene.</p>';
    list.querySelectorAll("[data-render]").forEach((b) => b.onclick = async () => {
      try { await api(`/api/jointlab/scenes/${encodeURIComponent(b.dataset.render)}/render`, { method: "POST", body: { samples: Number(b.dataset.samples) } }); }
      catch (e) { b.insertAdjacentHTML("afterend", ` <span class="tag bad">${esc(e.message)}</span>`); }
    });
  } catch (e) { list.textContent = e.message; }
  setTimeout(() => asstPosedScenes(list), 4000);
}
