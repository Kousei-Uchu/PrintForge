"use strict";
// Library clean-up (D59): analyse the library, see what was weeded out, review projects (groups of files, zips and folders that are one project).
// Nothing here moves or deletes a file.

const libState = { status: "proposed", q: "", sort: "name", page: 1, multi: true, open: new Set(), timer: null };
const ROLE_TAG = { primary: ["ok", "newest copy"], older_version: ["warn", "older version"], duplicate: ["", "identical copy"], member: ["", "member"] };

function libSummaryLine(s) {
  const proj = (s.groups.proposed || 0) + (s.groups.confirmed || 0);
  return `${s.assets.toLocaleString()} files found. <b>${s.shown_as_sources.toLocaleString()}</b> are print files${s.weeded_out ? `, and ${s.weeded_out.toLocaleString()} are hidden (older copies, G-code, presets)` : ""}.`
    + (s.unanalysed ? ` <span class="tag warn">${s.unanalysed.toLocaleString()} not sorted yet</span>` : "")
    + (proj ? ` ${(s.groups.proposed || 0).toLocaleString()} project(s) waiting for you to check (see the Projects button below).` : "");
}

async function libPanel() {
  const box = document.getElementById("lib-panel");
  if (!box) return;
  let s, st;
  try { [s, st] = await Promise.all([api("/api/library/summary"), api("/api/library/analyse")]); } catch (e) { box.innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; return; }
  const running = st.state === "running";
  box.innerHTML = `<h2>Your library</h2><div class="help" id="lib-sum">${libSummaryLine(s)}</div>
    <div class="toolbar"><button id="lib-run" ${running ? "disabled" : ""} title="Works out which files are print files, which are older copies, and which belong to the same project. Runs in the background. It never moves or deletes a file.">${running ? "Sorting your files..." : (s.unanalysed ? "Sort my files" : "Re-check projects")}</button>
      ${running ? '<button class="ghost" id="lib-cancel">Cancel</button>' : ""}
      <span id="lib-progress" class="muted">${running ? esc((st.step || "") + " " + (st.total ? `${st.done.toLocaleString()} / ${st.total.toLocaleString()}` : "")) : (st.state === "done" ? "Last run finished." : (st.state === "failed" ? "Failed: " + esc(st.error) : ""))}</span></div>`;
  document.getElementById("lib-run").onclick = async () => { await api("/api/library/analyse", { method: "POST", body: { steps: s.unanalysed ? ["classify", "group"] : ["group"] } }); libPoll(); };
  const c = document.getElementById("lib-cancel"); if (c) c.onclick = async () => { await api("/api/library/analyse/cancel", { method: "POST", body: {} }); };
  if (running) libPoll();
}

function libPoll() {
  clearTimeout(libState.timer);
  libState.timer = setTimeout(async () => {
    if (!document.getElementById("lib-panel")) return;
    await libPanel();
    const st = await api("/api/library/analyse").catch(() => null);
    if (st && st.state !== "running") { if (assetState.mode === "projects") loadProjects(); else loadAssetTable(); }
  }, 1500);
}

async function loadProjects() {
  const box = document.getElementById("asset-table");
  if (!box) return;
  const p = new URLSearchParams({ sort: libState.sort, page: libState.page, page_size: 40, min_files: libState.multi ? 2 : 1 });
  if (libState.status) p.set("status", libState.status);
  if (libState.q) p.set("q", libState.q);
  let d; try { d = await api("/api/library/groups?" + p); } catch (e) { box.innerHTML = `<div class="empty">${esc(e.message)}</div>`; return; }
  const pages = Math.max(1, Math.ceil(d.total / d.page_size));
  box.innerHTML = `<div class="toolbar">
      <select id="lp-status" title="Which projects"><option value="proposed" ${libState.status === "proposed" ? "selected" : ""}>To review</option><option value="confirmed" ${libState.status === "confirmed" ? "selected" : ""}>Confirmed</option><option value="ignored" ${libState.status === "ignored" ? "selected" : ""}>Ignored</option><option value="" ${libState.status === "" ? "selected" : ""}>All</option></select>
      <input id="lp-q" placeholder="Search project name" value="${esc(libState.q)}" size="26">
      <select id="lp-sort" title="Sort"><option value="name">Name</option><option value="files" ${libState.sort === "files" ? "selected" : ""}>Most files</option><option value="newest" ${libState.sort === "newest" ? "selected" : ""}>Recently changed</option></select>
      <label><input type="checkbox" id="lp-multi" ${libState.multi ? "checked" : ""}> Only projects with several files</label>
      ${libState.status === "proposed" && d.total ? `<button id="lp-all" title="Confirm every project listed under To review (all pages)">Confirm all ${d.total.toLocaleString()}</button>` : ""}</div>
    ${d.items.length ? `<table><thead><tr><th>Project</th><th>Files</th><th>Copies</th><th>Where</th><th>Status</th><th></th></tr></thead><tbody>
      ${d.items.map((g) => `<tr class="row grp" tabindex="0" data-g="${g.id}"><td>${esc(g.name)}${g.primary_name ? `<div class="muted">main: ${esc(g.primary_name)}</div>` : ""}</td>
        <td>${g.file_count}</td>
        <td>${Object.entries(g.roles || {}).map(([r, n]) => `<span class="tag ${(ROLE_TAG[r] || [""])[0]}" title="${esc((ROLE_TAG[r] || ["", r])[1])}">${n} ${esc((ROLE_TAG[r] || ["", r])[1])}</span>`).join(" ")}</td>
        <td>${Object.entries(g.locations || {}).map(([k, n]) => `${n} ${k === "file" ? "loose" : "in zips"}`).join(", ")}</td>
        <td>${statusTag(g.status === "confirmed" ? "available" : g.status === "ignored" ? "missing" : "scanning")} ${esc(g.status)}</td>
        <td>${g.status !== "confirmed" ? `<button class="ghost" data-conf="${g.id}">Confirm</button>` : ""}${g.status !== "ignored" ? ` <button class="ghost" data-ign="${g.id}" title="This is not one project: leave these files alone">Ignore</button>` : ` <button class="ghost" data-conf="${g.id}">Restore</button>`}</td></tr>
        <tr class="detail" id="gd-${g.id}" ${libState.open.has(g.id) ? "" : "hidden"}><td colspan="6"></td></tr>`).join("")}</tbody></table>
      <div class="pager"><button id="lp-prev" ${d.page <= 1 ? "disabled" : ""}>Prev</button><span>Page ${d.page} of ${pages} · ${d.total.toLocaleString()} projects</span><button id="lp-next" ${d.page >= pages ? "disabled" : ""}>Next</button></div>`
      : `<div class="empty">No projects here. ${libState.multi ? "Untick 'Only projects with several files' or " : ""}press “Sort my files” above.</div>`}`;
  const rebind = (id, key, fn = (e) => e.target.value) => { const el = document.getElementById(id); if (el) el.onchange = (e) => { libState[key] = fn(e); libState.page = 1; loadProjects(); }; };
  rebind("lp-status", "status"); rebind("lp-sort", "sort"); rebind("lp-multi", "multi", (e) => e.target.checked);
  let t; const q = document.getElementById("lp-q"); if (q) q.oninput = (e) => { clearTimeout(t); t = setTimeout(() => { libState.q = e.target.value; libState.page = 1; loadProjects(); }, 250); };
  const all = document.getElementById("lp-all");
  if (all) all.onclick = async () => { if (!confirm(`Confirm all ${d.total.toLocaleString()} proposed projects? Nothing is moved or deleted; this only tells Forge the grouping is right.`)) return; await api("/api/library/groups/confirm-all", { method: "POST", body: { min_files: libState.multi ? 2 : 1 } }); libPanel(); loadProjects(); };
  box.querySelectorAll("[data-conf]").forEach((b) => b.onclick = async (e) => { e.stopPropagation(); await api(`/api/library/groups/${b.dataset.conf}/status`, { method: "POST", body: { status: "confirmed" } }); libPanel(); loadProjects(); });
  box.querySelectorAll("[data-ign]").forEach((b) => b.onclick = async (e) => { e.stopPropagation(); await api(`/api/library/groups/${b.dataset.ign}/status`, { method: "POST", body: { status: "ignored" } }); libPanel(); loadProjects(); });
  box.querySelectorAll("tr.grp").forEach((tr) => {
    const toggle = () => libToggleGroup(Number(tr.dataset.g));
    tr.onclick = toggle;
    tr.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggle(); } };
    if (libState.open.has(Number(tr.dataset.g))) libFillGroup(Number(tr.dataset.g));
  });
  const prev = document.getElementById("lp-prev"), next = document.getElementById("lp-next");
  if (prev) prev.onclick = () => { libState.page--; loadProjects(); }; if (next) next.onclick = () => { libState.page++; loadProjects(); };
}

async function libToggleGroup(id) {
  const row = document.getElementById("gd-" + id);
  if (!row) return;
  if (libState.open.has(id)) { libState.open.delete(id); row.hidden = true; return; }
  libState.open.add(id); row.hidden = false; libFillGroup(id);
}

async function libFillGroup(id) {
  const cell = document.querySelector(`#gd-${id} td`);
  if (!cell) return;
  cell.innerHTML = '<span class="muted">Loading...</span>';
  let g; try { g = await api(`/api/library/groups/${id}`); } catch (e) { cell.innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; return; }
  cell.innerHTML = `<table><thead><tr><th></th><th>File</th><th>Copy</th><th>Where</th><th>Size</th><th>Modified</th><th></th></tr></thead><tbody>${g.members.map((m) => {
    const r = ROLE_TAG[m.group_role] || ["", m.group_role || ""];
    const where = m.source_type === "archive_entry" ? `${esc(m.physical_path)} <span class="muted">→ ${esc(m.internal_path)}</span>` : esc(m.physical_path);
    return `<tr><td>${assetThumb(m)}</td>
      <td>${esc(m.filename)}${m.origin_app ? ` <span class="muted">${esc(m.origin_app)}</span>` : ""}</td><td><span class="tag ${r[0]}">${esc(r[1])}</span>${m.role_note === "chosen by you" ? ' <span class="muted">(you chose)</span>' : ""}</td>
      <td class="path">${where}</td><td>${humanSize(m.file_size)}</td><td>${m.modified_at ? esc(String(m.modified_at).slice(0, 10)) : "-"}</td>
      <td>${m.group_role !== "primary" ? `<button class="ghost" data-prim="${m.id}" title="Use this copy as the main one instead of the newest">Make main</button>` : ""} <button class="ghost" data-out="${m.id}" title="This file is not part of this project">Remove from project</button></td></tr>`;
  }).join("")}</tbody></table>`;
  cell.querySelectorAll("[data-prim]").forEach((b) => b.onclick = async () => { await api(`/api/library/groups/${id}/primary`, { method: "POST", body: { asset_id: Number(b.dataset.prim) } }); libFillGroup(id); });
  cell.querySelectorAll("[data-out]").forEach((b) => b.onclick = async () => { await api(`/api/library/assets/${b.dataset.out}/group`, { method: "POST", body: { group_id: null } }); libFillGroup(id); libPanel(); });
}
