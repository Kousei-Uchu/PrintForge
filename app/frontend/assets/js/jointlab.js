"use strict";
/* Pose & render. JointLab runs inside Forge. "#jointlab" has everything on one page; "/pose", "/view" and "/renders" are the
   separate pages for a second window or screen. Also: the prompt for desktop programs Forge needs and cannot find. */

const JL_VIEWS = [["", "Everything"], ["pose", "Posing"], ["view", "Live preview"], ["renders", "Renders"], ["cast", "PC screen"]];

async function renderJointlab(view, arg) {
  if (arg === "cast") return renderCast(view);
  const has = (part) => !arg || arg === part;
  view.innerHTML = `<p>${JL_VIEWS.map(([id, t]) => `<a href="#jointlab${id ? "/" + id : ""}">${t}</a>`).join(" · ")}
      ${arg ? "" : '· <button id="jl-pose-win">Posing in own window</button> <button id="jl-view-win">Preview in own window</button>'}</p>
    <p id="jl-note" class="muted">Starting the posing view…</p>
    ${has("pose") ? '<div class="card"><iframe id="jl-pose" title="Posing" allow="xr-spatial-tracking; fullscreen; camera" style="width:100%;height:75vh;border:0"></iframe></div>' : ""}
    ${has("view") ? `<div class="card"><b>Live preview</b><iframe id="jl-view" title="Live preview" allow="xr-spatial-tracking; fullscreen" style="width:100%;height:${arg ? "80vh" : "45vh"};border:0"></iframe></div>` : ""}
    ${has("renders") ? '<div class="card"><b>Exported scenes</b> <label>Samples <input type="number" id="jl-samples" value="128" min="1" max="4096"></label><div id="jl-scenes"></div></div><div id="jl-list"></div>' : ""}`;
  const q = (s) => view.querySelector(s), note = q("#jl-note");
  const fail = (e) => { if (note.isConnected) note.textContent = e.message; };
  if (!arg) {
    q("#jl-pose-win").onclick = () => window.open("#jointlab/pose", "jl-pose");
    q("#jl-view-win").onclick = () => window.open("#jointlab/view", "jl-view");
  }

  const connect = async (tries) => {
    const app = await api("/api/jointlab/app");
    if (!note.isConnected) return;                                   // the person moved to another page
    if (app.error) { note.textContent = app.error; return; }
    if (!app.ready) {
      if (tries > 60) { note.textContent = "The posing view did not start. See data/jointlab/server.log."; return; }
      setTimeout(() => connect(tries + 1).catch(fail), 500);
      return;
    }
    note.textContent = "";
    if (q("#jl-pose")) q("#jl-pose").src = app.url;
    if (q("#jl-view")) q("#jl-view").src = app.url + "?follow=1";
  };
  connect(0).catch(fail);
  if (!has("renders")) return;

  let waiting = false;
  const refresh = async () => {
    const [scenes, rows] = await Promise.all([api("/api/jointlab/scenes"), api("/api/jointlab/renders")]);
    const box = q("#jl-scenes"), list = q("#jl-list");
    if (!list.isConnected) return;
    box.innerHTML = scenes.map((s) => `<p><button data-scene="${esc(s)}">Render</button> ${esc(s)}</p>`).join("")
      || '<p class="muted">None yet. Press <b>Export scene</b> in the posing view.</p>';
    list.innerHTML = rows.map((r) => `<div class="card"><b>${esc(r.name || "scene")}</b> <span class="muted">${esc(r.state || "")}</span>
      ${r.state === "done" ? `<a href="/api/jointlab/renders/${esc(r.id)}/image" target="_blank"><img src="/api/jointlab/renders/${esc(r.id)}/image" alt="render" style="display:block;max-width:100%"></a>` : ""}
      ${r.error ? `<p>${esc(r.error)}</p>` : ""}</div>`).join("");
    box.querySelectorAll("[data-scene]").forEach((b) => b.onclick = async () => {
      try {
        await api(`/api/jointlab/scenes/${encodeURIComponent(b.dataset.scene)}/render`, { method: "POST", body: { samples: Number(q("#jl-samples").value) || 128 } });
        await refresh();
      } catch (e) { fail(e); if (/blender/i.test(e.message)) showRequiredApps(true); }
    });
    waiting = rows.some((r) => r.state === "rendering" || r.state === "queued");
  };
  // exports happen inside the posing view, so look again every few seconds while this page is open
  const poll = () => { if (note.isConnected) refresh().catch(fail).finally(() => setTimeout(poll, waiting ? 2000 : 5000)); };
  poll();
}

async function showRequiredApps(always) {
  const { apps, missing } = await api("/api/apps");
  if (!always && (!missing.length || sessionStorage.getItem("forge.apps.later"))) return;
  document.getElementById("jl-apps")?.remove();
  const box = document.createElement("div");
  box.id = "jl-apps"; box.className = "overlay";
  box.innerHTML = `<div class="palette" role="dialog" aria-label="Programs Forge needs" style="padding:16px">
    <p>Forge needs these programs, at the versions listed. You can have Forge install any that are missing. You need at least one of the two slicers.</p>
    ${apps.map((a) => `<p><b>${esc(a.name)}</b> (${esc(a.why)}) · ${a.minimum ? "version " + esc(a.minimum) + " or newer" : "any version"}${a.maximum ? ", up to " + esc(a.maximum) : ""}<br>
      ${a.found && !a.too_old ? "Installed " + esc(a.version || "") : (a.too_old ? "Too old: " + esc(a.version) : "Not found")}
      ${a.found && !a.too_old ? "" : a.installing ? " · installing, follow the installer's window" : a.can_install && !a.found ? ` <button data-install="${esc(a.key)}">Install</button>` : ""}
      ${a.found && !a.too_old ? "" : ` <a href="${esc(a.url)}" target="_blank" rel="noopener">Download page</a>`}</p>`).join("")}
    <p><button data-check>Check again</button> <button data-close>Close</button></p><p data-msg class="muted"></p></div>`;
  document.body.appendChild(box);
  box.querySelector("[data-close]").onclick = () => { sessionStorage.setItem("forge.apps.later", "1"); box.remove(); };
  box.querySelector("[data-check]").onclick = () => showRequiredApps(true);
  box.querySelectorAll("[data-install]").forEach((b) => b.onclick = async () => {
    try {
      await api(`/api/apps/${b.dataset.install}/install`, { method: "POST", body: { confirm: true } });
      await showRequiredApps(true);
    } catch (e) { box.querySelector("[data-msg]").textContent = e.message; }
  });
}

showRequiredApps(false).catch((e) => console.warn("could not check required programs", e));
