"use strict";
/* Assisted mode, render scene part 1 (0.31.0, D62): Blender builds the product's scene from the saved model. Parts, a pivot for every confirmed
   joint (with its range limit), one material per colour slot. Posing and the camera are done in Blender for now; renders come in 0.32.0.
   Depends on assisted.js (the `asst` state). */

const asc = { data: null, variant: "", replace: false, timer: null, msg: "" };

async function asstRenderRenderScene() {
  const box = document.getElementById("as-render");
  if (!box) return;
  const d = asst.model;
  if (!d || !d.model) { box.innerHTML = ""; asc.data = null; return; }
  try { asc.data = await api(`/api/products/${asst.product.id}/render-scene`); }
  catch (e) { box.innerHTML = `<div class="panel"><span class="tag bad">${esc(e.message)}</span></div>`; return; }
  ascDraw();
  if (asc.data.build.state === "running") ascPoll();
}

function ascDraw() {
  const box = document.getElementById("as-render");
  const d = asst.model, sc = asc.data.scene, b = asc.data.build;
  const running = b.state === "running";
  const mineBuild = b.kind === "build" || b.kind === undefined;
  const sources = { "variant filament": "the variant's filament", "placeholder filament": "the slot's placeholder filament", "unfilled": "no filament: grey" };
  let body = "";
  if (sc.exists) {
    const w = sc.warnings || [];
    body = `<div class="toolbar">${sc.out_of_date ? '<span class="tag warn">Older than your model: rebuild to include your latest changes</span>' : '<span class="tag ok">Up to date</span>'}
        ${sc.file_present ? "" : '<span class="tag bad">the scene file is missing from the data folder</span>'}
        <span class="muted">Built ${esc(fmtDate(sc.built_at))} with Blender ${esc(sc.blender || "?")}, ${esc(humanSize(sc.size_bytes))}</span></div>
      <table><thead><tr><th>Object</th><th>Size</th><th>Parts</th><th>Joints</th></tr></thead><tbody>${sc.objects.map((o) =>
        `<tr><td>${esc(o.name)}${o.quantity > 1 ? ` <span class="muted">(needs ${o.quantity}; one is built)</span>` : ""}</td><td>${o.size_mm.map((x) => esc(x)).join(" x ")} mm</td><td>${o.parts}</td><td>${o.joints}</td></tr>`).join("")}</tbody></table>
      <div class="muted">Colours: ${sc.slots.length ? sc.slots.map((x) => `${esc(x.name)} uses ${esc(sources[x.source] || x.source)}${x.filament ? " (" + esc(x.filament.name) + ")" : ""}`).join("; ") : "no colour slots yet, every part is grey"} ${(sc.paint || []).length ? "<br>Painted by the file: " + sc.paint.map((x) => `filament ${esc(x.number)} uses ${x.source === "variant filament" ? "the variant's filament (" + esc(x.filament.name) + ")" : x.source === "file colour" ? "the file's own colour" : "no colour: grey"}`).join("; ") : ""}</div>
      ${w.length ? `<details open><summary>${w.length} note(s) from the build</summary><ul>${w.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></details>` : ""}
      <div class="muted mono" style="margin:6px 0">${esc(sc.file)}${sc.previous_exists ? "<br>the scene before the last rebuild is kept next to it as scene.previous.blend" : ""}</div>
      <div class="toolbar"><button id="asc-open" ${sc.file_present ? "" : "disabled"} title="opens Blender's window on this scene, on this PC">Open in Blender</button>
        <label class="muted"><input type="checkbox" id="asc-replace" ${asc.replace ? "checked" : ""}> replace the scene when building again (positions you set in Blender are lost; the old file is kept once)</label></div>`;
  } else {
    body = '<div class="muted">No scene built yet.</div>';
  }
  box.innerHTML = `<div class="panel"><h2>Render scene (Blender)</h2>
    <p class="muted">Blender builds one scene for the product from what you saved above: every part of the chosen objects as its own mesh, a pivot at each joint you confirmed
      (hinges turn only about their axis and stop at the range you set), and one material per colour slot made from the filament's saved properties. If the product has
      several objects, one of each is laid out in a row. You then pose it and set the camera in Blender, and step 7 reads them back and renders. Colours painted
      inside the file are built too: each filament the file paints with becomes a material, coloured by the variant's paint-colour mapping (or the file's own colour). This was written against Blender's documented Python interface and tried in Blender 5.0.1 only.</p>
    <div class="toolbar"><label>Colour the scene with <select id="asc-variant"><option value="">the placeholder filaments</option>${d.variants.map((v) => `<option value="${v.id}" ${String(v.id) === String(asc.variant) ? "selected" : ""}>${esc(v.title || "variant " + v.id)}</option>`).join("")}</select></label>
      <button class="primary" id="asc-build" ${running ? "disabled" : ""}>${sc.exists ? "Build the scene again" : "Build the scene"}</button>
      <span id="asc-msg">${running && mineBuild ? `<span class="tag">${esc(b.step || "working")}</span>` : (running ? '<span class="tag">Blender is busy with another job</span>' : (asc.msg || ""))}</span></div>
    ${b.state === "failed" && mineBuild ? `<div class="tag bad" style="white-space:normal">${esc(b.error)}</div>` : ""}
    ${body}</div>`;
  document.getElementById("asc-variant").onchange = (e) => { asc.variant = e.target.value; };
  document.getElementById("asc-build").onclick = ascBuild;
  const op = document.getElementById("asc-open"); if (op) op.onclick = ascOpen;
  const rp = document.getElementById("asc-replace"); if (rp) rp.onchange = (e) => { asc.replace = e.target.checked; };
}

async function ascBuild() {
  asc.msg = "";
  try {
    await api(`/api/products/${asst.product.id}/render-scene/build`, { method: "POST", body: { variant_id: asc.variant ? Number(asc.variant) : null, replace: asc.replace } });
    asc.data.build = { state: "running", step: "starting" }; ascDraw(); ascPoll();
  } catch (e) { asc.msg = `<span class="tag bad">${esc(e.message)}</span>`; ascDraw(); }
}

function ascPoll() {
  clearTimeout(asc.timer);
  asc.timer = setTimeout(async () => {
    if (!document.getElementById("as-render")) return;
    try { asc.data = await api(`/api/products/${asst.product.id}/render-scene`); } catch (e) { return; }
    ascDraw();
    if (asc.data.build.state === "running") ascPoll(); else { asc.replace = false; if (typeof asstRenderRenders === "function") asstRenderRenders(); }
  }, 1500);
}

async function ascOpen() {
  try { await api(`/api/products/${asst.product.id}/render-scene/open`, { method: "POST" }); asc.msg = '<span class="tag ok">Blender is starting on this PC</span>'; }
  catch (e) { asc.msg = `<span class="tag bad">${esc(e.message)}</span>`; }
  ascDraw();
}
