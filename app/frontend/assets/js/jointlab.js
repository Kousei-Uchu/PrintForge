"use strict";
/* JointLab render: pick the two files of an exported scene, render them with Blender, see the pictures. */

async function renderJointlab(view) {
  view.innerHTML = `<div class="card">
    <p>In JointLab, press <b>Export scene</b>. Then choose both files from the new folder: <code>scene.json</code> and <code>model.glb</code>.</p>
    <p><input type="file" id="jl-files" multiple accept=".json,.glb">
       <label>Samples <input type="number" id="jl-samples" value="128" min="1" max="4096"></label>
       <button id="jl-go">Render</button></p>
    <p id="jl-note" class="muted"></p></div><div id="jl-list"></div>`;
  const note = view.querySelector("#jl-note"), list = view.querySelector("#jl-list");

  const refresh = async () => {
    const rows = await api("/api/jointlab/renders");
    if (!list.isConnected) return;                      // the person moved to another page
    list.innerHTML = rows.map((r) => `<div class="card"><b>${esc(r.name || "scene")}</b> <span class="muted">${esc(r.state || "")}</span>
      ${r.state === "done" ? `<a href="/api/jointlab/renders/${esc(r.id)}/image" target="_blank"><img src="/api/jointlab/renders/${esc(r.id)}/image" alt="render" style="display:block;max-width:100%"></a>` : ""}
      ${r.error ? `<p>${esc(r.error)}</p>` : ""}</div>`).join("") || '<div class="empty">No renders yet.</div>';
    if (rows.some((r) => r.state === "rendering")) setTimeout(() => refresh().catch((e) => { note.textContent = e.message; }), 2000);
  };

  const base64 = (file) => new Promise((done, fail) => {
    const reader = new FileReader();
    reader.onload = () => done(reader.result.split(",")[1]);
    reader.onerror = () => fail(new Error("could not read " + file.name));
    reader.readAsDataURL(file);
  });

  view.querySelector("#jl-go").onclick = async () => {
    const files = [...view.querySelector("#jl-files").files];
    const scene = files.find((f) => f.name.endsWith(".json")), model = files.find((f) => f.name.endsWith(".glb"));
    if (!scene || !model) { note.textContent = "Choose both scene.json and model.glb."; return; }
    try {
      note.textContent = "Sending…";
      const text = await scene.text();
      await api("/api/jointlab/renders", { method: "POST", body: {
        scene: text, glb_base64: await base64(model), samples: Number(view.querySelector("#jl-samples").value) || 128,
        name: (JSON.parse(text).model || {}).source || "scene" } });
      note.textContent = "";
      await refresh();
    } catch (e) { note.textContent = e.message; }
  };
  await refresh();
}
