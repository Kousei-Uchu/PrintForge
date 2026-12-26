"use strict";

const assetState = { source_host: "", q: "", extension: "", category: "", availability: "available", source_type: "",
                     duplicates_only: false, view: "sources", mode: "files", sort: "filename", order: "asc", page: 1, page_size: 50 };
let scanPoll = null;

function statusTag(s) {
  const cls = s === "available" || s === "completed" || s === "indexed" ? "ok"
            : s === "failed" || s === "inaccessible" || s === "hash_failed" ? "bad" : "warn";
  return `<span class="tag ${cls}">${esc(s)}</span>`;
}

async function renderDashboard(view) {
  const safe = (path, dflt) => api(path).catch(() => dflt);
  const [s, ps, ms, pr, fl, pf, an, ap, jb] = await Promise.all([api("/api/assets/stats"), api("/api/products/stats"), safe("/api/matching/stats", { by_match_status: {} }),
    safe("/api/printers", { items: [] }), safe("/api/filaments", { items: [] }), safe("/api/slicing/profiles", { items: [] }), safe("/api/production/analytics", {}),
    safe("/api/approvals", { items: [] }), safe("/api/jobs?limit=5&top_level=true", { items: [] })]);
  const n = { printers: pr.items.length, profiles: pf.items.length, filaments: fl.items.length, products: ps.total_products, files: s.total_assets,
    matched: (ms.by_match_status.confirmed || 0), sliced: an.statistics_records || 0 };
  const steps = [
    { done: n.printers > 0 && n.profiles > 0, title: "Set up your printers and slicer profiles", why: n.printers ? `${n.printers} printer(s) and ${n.profiles} profile(s) set up.` : "Forge reads the settings you already saved in OrcaSlicer or Bambu Studio. You don't type anything.",
      go: `<button class="primary" id="dh-sync">Find my printers and profiles</button><a class="btn" href="#slicing">Set up by hand</a>` },
    { done: n.filaments > 0, title: "Add the filaments you own", why: n.filaments ? `${n.filaments} filament(s) added.` : "Colour, material and price of each spool. Forge uses them for colours and to work out cost.",
      go: `<a class="btn primary" href="#filaments">Add filaments</a>` },
    { done: n.products > 0, title: "Bring in your products from Shopify", why: n.products ? `${n.products} product(s) loaded.` : "Forge keeps a read-only copy. It never changes your shop unless you ask it to.",
      go: `<a class="btn primary" href="#products">Get my products</a>` },
    { done: n.files > 0, title: "Find your 3D files", why: n.files ? `${n.files} file(s) found (${humanSize(s.total_bytes)}).` : "Tell Forge which folders hold your 3MF, STL and OBJ files. It only reads them.",
      go: `<a class="btn primary" href="#assets">Scan for files</a>` },
    { done: n.matched > 0, title: "Match files to products", why: n.matched ? `${n.matched} product(s) have a file.` : "Forge suggests a file for each product. You confirm the good ones.",
      go: `<a class="btn primary" href="#matching">Match files</a>` },
    { done: n.sliced > 0, title: "Slice a product", why: n.sliced ? `${n.sliced} slice(s) done. Open one to slice more.` : "Pick a product, choose its objects and press Slice. You get print time, filament used and cost.",
      go: `<a class="btn primary" href="#assisted">Slice a product</a>` },
  ];
  const next = steps.findIndex((x) => !x.done);
  const doneCount = steps.filter((x) => x.done).length;
  const last = s.last_scan;
  const glance = (num, label, href) => `<a class="card" href="${href}"><div class="n">${esc(num)}</div><div class="l">${esc(label)}</div></a>`;
  view.innerHTML = `
    <div id="dash-attn"></div>
    <div id="dash-auto" class="panel"></div>
    <div class="panel"><h2>${doneCount === steps.length ? "You're all set up" : "Start here"} <span class="tag ${doneCount === steps.length ? "ok" : ""}">${doneCount} of ${steps.length} done</span></h2>
      <p class="lead">${doneCount === steps.length ? "Everything is ready. You can redo any step at any time." : "Do these in order. The highlighted one is what to do next."}</p>
      <ol class="todo">${steps.map((x, i) => `<li class="${x.done ? "done" : i === next ? "next" : ""}"><span class="num">${x.done ? "✓" : i + 1}</span>
        <div><h3>${esc(x.title)}</h3><p>${esc(x.why)}</p></div><div class="go">${i === next ? x.go : x.go.replace(/class="primary"/, 'class=""').replace(/class="btn primary"/, 'class="btn"')}</div></li>`).join("")}</ol>
      <div id="dh-msg" class="help"></div></div>
    <div class="cards">${glance(n.products.toLocaleString(), "Products", "#products")}${glance(n.files.toLocaleString(), "3D files", "#assets")}${glance(n.matched.toLocaleString(), "Products with a file", "#matching")}${glance(n.sliced.toLocaleString(), "Slices done", "#production")}</div>
    ${(s.by_availability.missing || 0) ? `<div class="banner warn"><b class="bt">${(s.by_availability.missing).toLocaleString()} file(s) are missing from disk.</b> They were found before but have been moved or deleted. <a href="#assets">See them</a></div>` : ""}
    <details class="more"><summary>More detail about your library</summary>
      <div class="panel"><h2>Files by type</h2>${Object.entries(s.by_extension || {}).map(([k, v]) => `<span class="tag">${esc(k)}: ${v}</span> `).join("") || '<span class="muted">No files yet.</span>'}</div>
      <div class="panel"><h2>Last scan</h2>${last ? scanSummary(last) : '<span class="muted">No scans yet.</span>'}</div></details>`;
  const sy = document.getElementById("dh-sync");
  if (sy) sy.onclick = async () => {
    const m = document.getElementById("dh-msg"); sy.disabled = true; m.textContent = "Reading your slicer presets...";
    try { const r = await slicerSyncAll(); m.innerHTML = r.html; if (r.found) setTimeout(() => renderDashboard(view), 1200); } catch (e) { m.innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; }
    sy.disabled = false;
  };
  dashAutopilot(document.getElementById("dash-auto"));
  const attn = document.getElementById("dash-attn");
  attn.innerHTML = (ap.items.length ? `<div class="banner warn"><b class="bt">${ap.items.length} thing(s) waiting for your approval.</b> <a href="#jobs">Review them</a></div>` : "") +
    (jb.items.length ? `<div class="panel"><h2>Recent background tasks</h2>${jb.items.map((j) => `<div class="cand">#${j.id} ${esc(j.description || j.task_type)} ${jobTag(j.status)}</div>`).join("")}</div>` : "");
}

function scanSummary(run) {
  const st = run.stats || {};
  return `<div>${statusTag(run.status)} <span class="muted">#${run.id} · ${esc(run.mode)} · ${fmtDate(run.started_at)}</span></div>
    <div class="muted" style="margin-top:4px">${st.files_seen ?? 0} files seen · ${st.assets_new ?? 0} new · ${st.assets_updated ?? 0} updated ·
      ${st.assets_unchanged ?? 0} unchanged · ${st.files_hashed ?? 0} hashed · ${st.errors ?? 0} issues ·
      ${st.marked_missing ?? 0} missing</div>
    ${run.error ? `<div class="tag bad">${esc(run.error)}</div>` : ""}`;
}

async function renderAssets(view) {
  // the first page of files is asked for at the same time as the counts; it is kept for 5 seconds so loadAssetTable below reuses the answer
  const firstPage = assetState.mode === "files" ? new URLSearchParams(Object.entries(assetState).filter(([, v]) => v !== "" && v !== false)) : null;
  const [stats] = await Promise.all([api("/api/assets/stats"), firstPage ? api("/api/assets?" + firstPage, { ttl: 5000 }).catch(() => null) : null]);
  const opt = (obj, cur) => `<option value="">All</option>` + Object.keys(obj).map((k) => `<option ${k === cur ? "selected" : ""}>${esc(k)}</option>`).join("");
  view.innerHTML = `
    <div class="panel" id="scan-panel"><h2>Look for new files</h2>
      <div class="toolbar" style="margin-bottom:6px">
        <input id="scan-roots" type="text" size="46" placeholder="Folders to look in, e.g. C:\\Models  (leave empty for your usual folders)">
        <button class="primary" id="scan-btn">Scan for files</button>
        <button id="scan-cancel" class="ghost" hidden>Cancel</button>
      </div>
      <label class="help"><input type="checkbox" id="scan-full"> Check every file again, even ones that haven't changed (much slower)</label>
      <div id="scan-status" class="help"></div>
    </div>
    <div class="panel" id="lib-panel"></div>
    <div class="toolbar">
      <input id="f-q" type="search" placeholder="Search by file name or folder" value="${esc(assetState.q)}" size="34">
      <select id="f-ext" title="File type">${opt(stats.by_extension, assetState.extension).replace(">All<", ">Any file type<")}</select>
      <span class="seg" role="group" aria-label="Show files or projects"><button id="m-files" class="${assetState.mode === "files" ? "primary" : "ghost"}">Files</button><button id="m-projects" class="${assetState.mode === "projects" ? "primary" : "ghost"}">Projects</button></span>
    </div>
    <details class="more"><summary>More filters</summary>
      <div class="toolbar">
      <select id="f-view" title="Which files">
        <option value="sources" ${assetState.view === "sources" ? "selected" : ""}>Print files (newest copy of each)</option>
        <option value="all" ${assetState.view === "all" ? "selected" : ""}>Everything</option>
        <option value="other" ${assetState.view === "other" ? "selected" : ""}>Hidden by default (G-code, presets, older copies)</option></select>
      <select id="f-cat" title="Kind of file">${opt(stats.by_category, assetState.category).replace(">All<", ">Any kind<")}</select>
      <select id="f-av" title="Is the file still on disk?">${opt(stats.by_availability, assetState.availability).replace(">All<", ">Present or missing<")}</select>
      <select id="f-src" title="Where the file sits"><option value="">Loose files and files inside archives</option>
        <option value="file" ${assetState.source_type === "file" ? "selected" : ""}>Loose files only</option>
        <option value="archive_entry" ${assetState.source_type === "archive_entry" ? "selected" : ""}>Inside archives (zip, rar...) only</option></select>
      <select id="f-host" title="Website the file was downloaded from"><option value="">Downloaded from anywhere</option></select>
      <button class="ghost" id="f-refresh-src" title="Ask Windows where older files were downloaded from (read only)">Check where files came from</button><span class="muted" id="f-src-msg"></span>
      <label><input type="checkbox" id="f-dup" ${assetState.duplicates_only ? "checked" : ""}> Show only files that exist twice</label>
      </div></details>
    <div id="asset-table"></div>`;

  const bind = (id, key, ev = "change", fn = (e) => e.target.value) =>
    document.getElementById(id).addEventListener(ev, (e) => { assetState[key] = fn(e); assetState.page = 1; loadAssetTable(); });
  let t; document.getElementById("f-q").addEventListener("input", (e) => {
    clearTimeout(t); t = setTimeout(() => { assetState.q = e.target.value; assetState.page = 1; loadAssetTable(); }, 250); });
  bind("f-ext", "extension"); bind("f-cat", "category"); bind("f-av", "availability"); bind("f-src", "source_type");
  bind("f-dup", "duplicates_only", "change", (e) => e.target.checked);
  bind("f-view", "view"); bind("f-host", "source_host");
  api("/api/assets/source-hosts").then((h) => {
    const sel = document.getElementById("f-host"); if (!sel) return;
    sel.innerHTML = '<option value="">Downloaded from anywhere</option>' + h.hosts.map((x) => `<option value="${esc(x.host)}">${esc(x.host)} (${x.count})</option>`).join("") +
      `<option value="none">Unknown source (${h.unknown})</option>`;
    sel.value = assetState.source_host;
    document.getElementById("f-src-msg").textContent = assetState.srcMsg || (h.unchecked ? `${h.unchecked} files not checked yet` : "");
  }).catch(() => {});
  document.getElementById("f-refresh-src").onclick = async (e) => {
    e.target.disabled = true; const m = document.getElementById("f-src-msg"); m.textContent = "Checking...";
    try { const r = await api("/api/assets/refresh-sources", { method: "POST" }); assetState.srcMsg = `Checked ${r.checked} files, ${r.found} have a download source.`; apiForget(); renderAssets(view); }
    catch (err) { m.textContent = err.message; } finally { e.target.disabled = false; }
  };
  document.getElementById("m-files").onclick = () => { assetState.mode = "files"; renderAssets(view); };
  document.getElementById("m-projects").onclick = () => { assetState.mode = "projects"; renderAssets(view); };
  libPanel();

  document.getElementById("scan-btn").addEventListener("click", startScan);
  document.getElementById("scan-cancel").addEventListener("click", cancelScan);
  if (assetState.mode === "projects") await loadProjects(); else await loadAssetTable();
  pollScan(true);
}

async function loadAssetTable() {
  const box = document.getElementById("asset-table");
  if (!box) return;
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(assetState)) if (v !== "" && v !== false) p.set(k, v);
  let data;
  try { data = await api("/api/assets?" + p); } catch (e) { box.innerHTML = `<div class="empty">${esc(e.message)}</div>`; return; }
  if (!data.items.length) { box.innerHTML = `<div class="empty">No files match. Press “Scan for files” above, or clear the filters.</div>`; return; }
  const th = (key, label) => `<th class="sortable" data-sort="${key}">${label}${assetState.sort === key ? (assetState.order === "asc" ? " ▲" : " ▼") : ""}</th>`;
  const pages = Math.max(1, Math.ceil(data.total / data.page_size));
  box.innerHTML = `<table><thead><tr>${th("filename", "Name")}${th("extension", "Type")}${th("file_size", "Size")}
      <th>Folder</th><th>Status</th></tr></thead><tbody>
    ${data.items.map((a) => `<tr class="row" tabindex="0" data-id="${a.id}">
      <td>${assetThumb(a)}${esc(a.filename)}${a.source_host ? ` <span class="tag info" title="${esc(a.source_url || a.referrer_url || "")}">from ${esc(a.source_host)}</span>` : ""}${a.print_role && a.print_role !== "model" ? ` <span class="tag" title="${esc(a.role_note || "")}">${esc(a.print_role.replace("_", " "))}</span>` : ""}${a.group_role === "older_version" || a.group_role === "duplicate" ? ` <span class="tag warn">${a.group_role === "duplicate" ? "identical copy" : "older version"}</span>` : ""}${a.duplicate_count > 1 ? ` <span class="tag warn" title="Identical content exists in ${a.duplicate_count} places">×${a.duplicate_count}</span>` : ""}</td>
      <td>${esc(a.extension)}</td><td>${humanSize(a.file_size)}</td>
      <td class="path">${esc(a.virtual_path)}</td><td>${statusTag(a.availability_status)}</td></tr>`).join("")}
    </tbody></table>
    <div class="pager"><button id="pg-prev" ${data.page <= 1 ? "disabled" : ""}>Prev</button>
      <span>Page ${data.page} of ${pages} · ${data.total.toLocaleString()} files</span>
      <button id="pg-next" ${data.page >= pages ? "disabled" : ""}>Next</button></div>`;
  box.querySelectorAll("th.sortable").forEach((el) => el.addEventListener("click", () => {
    const k = el.dataset.sort;
    assetState.order = assetState.sort === k && assetState.order === "asc" ? "desc" : "asc";
    assetState.sort = k; loadAssetTable(); }));
  box.querySelectorAll("tr.row").forEach((el) => { el.addEventListener("click", () => openAsset(el.dataset.id));
    el.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); openAsset(el.dataset.id); } }); });
  document.getElementById("pg-prev").onclick = () => { assetState.page--; loadAssetTable(); };
  document.getElementById("pg-next").onclick = () => { assetState.page++; loadAssetTable(); };
}

async function openAsset(id) {
  const a = await api(`/api/assets/${id}`);
  const kv = [["Path", a.virtual_path], ["Source", a.source_type === "archive_entry" ? "inside archive" : "file"],
    ["Size", humanSize(a.file_size)], ["Modified", fmtDate(a.modified_at)], ["Category", a.category],
    ["Availability", a.availability_status], ["Index status", a.scan_status + (a.scan_error ? ` (${a.scan_error})` : "")],
    ["Last indexed", fmtDate(a.last_indexed_at)]];
  document.getElementById("drawer-title").textContent = a.filename;
  document.getElementById("drawer-body").innerHTML = `
    <dl class="kv">${kv.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("")}
      <dt>SHA-256</dt><dd class="mono">${esc(a.sha256 || "-")}</dd></dl>
    ${(a.duplicates || []).length ? `<div class="panel"><h2>Exact duplicates</h2>${a.duplicates.map((d) => `<div class="mono">${esc(d.virtual_path)}</div>`).join("")}</div>` : ""}
    ${(a.linked_products || []).length ? `<div class="panel"><h2>Linked products</h2>${a.linked_products.map((l) => `<div>${esc(l.title)} <span class="tag ${l.status === "confirmed" ? "ok" : ""}">${esc(l.status)}${l.status === "suggested" ? " " + l.score : ""}</span></div>`).join("")}</div>` : ""}
    <div class="toolbar"><button id="reinspect">Re-inspect</button>
      ${a.source_type === "file" ? '<button id="slice-this">Slice...</button>' : ""}</div>
    <h2>Metadata</h2><pre>${esc(JSON.stringify(a.metadata, null, 2))}</pre>`;
  document.getElementById("reinspect").onclick = async (e) => {
    e.target.disabled = true;
    try { await api(`/api/assets/${id}/inspect`, { method: "POST" }); await openAsset(id); loadAssetTable(); }
    catch (err) { alert(err.message); e.target.disabled = false; }
  };
  const sl = document.getElementById("slice-this");
  if (sl) sl.onclick = () => { slicePrefill = { id: a.id, name: a.filename }; document.getElementById("drawer").hidden = true; location.hash = "#slicing"; };
  document.getElementById("drawer").hidden = false;
}

async function startScan() {
  const roots = document.getElementById("scan-roots").value.split(",").map((s) => s.trim()).filter(Boolean);
  try {
    await api("/api/assets/scan", { method: "POST", body: { roots: roots.length ? roots : null, full_verify: document.getElementById("scan-full").checked } });
    pollScan(true);
  } catch (e) { document.getElementById("scan-status").innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; }
}

async function cancelScan() {
  const { items } = await api("/api/assets/scans?limit=1");
  if (items[0]) await api(`/api/assets/scans/${items[0].id}/cancel`, { method: "POST" }).catch(() => {});
}

async function pollScan(initial = false) {
  clearTimeout(scanPoll);
  const panel = document.getElementById("scan-status");
  if (!panel) return;
  let items;
  try { ({ items } = await api("/api/assets/scans?limit=1")); } catch (_) { return; }
  const run = items[0];
  const active = run && (run.status === "running" || run.status === "queued");
  document.getElementById("scan-btn").disabled = !!active;
  document.getElementById("scan-cancel").hidden = !active;
  if (run) {
    const cur = run.stats && run.stats.current_path ? `<div class="mono muted">${esc(run.stats.current_path)}</div>` : "";
    panel.innerHTML = (active ? '<div class="progress"><i></i></div>' : "") + scanSummary(run) + cur;
  }
  if (active) scanPoll = setTimeout(() => { pollScan(); loadAssetTable(); }, 1500);
  else if (!initial) loadAssetTable();
}


// --- Autopilot (0.47.0): one click runs scan -> match -> models -> joints -> slice -> render in the background and reports when done ------------------
let _autoTimer = null;
async function dashAutopilot(box) {
  if (!box) return;
  clearTimeout(_autoTimer);
  let j = null;
  try { j = (await api("/api/autopilot/latest")).job; } catch (_) { /* older server */ }
  const tags = (xs, cls) => (xs && xs.length ? `<details><summary class="muted">${xs.length} ${cls === "bad" ? "problem(s)" : "thing(s) that need you"}</summary><ul>${xs.slice(0, 60).map((x) => `<li>${esc(x)}</li>`).join("")}</ul></details>` : "");
  let body;
  if (j && j.active) {
    body = `<p><span class="tag warn">running</span> step <b>${esc(j.stage || "starting")}</b> (${Math.round((j.progress || 0) * 100)}%)</p>
      <div class="muted">${(j.events || []).slice(-4).map((e) => esc(e.message || "")).join("<br>")}</div>
      <div class="toolbar"><button id="ap-cancel">Stop</button></div>`;
  } else {
    body = `<p class="lead">Reads your slicer presets, scans your folders, matches files, sets up models and joints, slices and renders everything it can. You get a notification and a report when it ends. Safe to leave running.</p>
      <div class="toolbar"><button class="primary" id="ap-run">Run everything</button></div>`;
    if (j && j.status === "completed") body += `<p><span class="tag ok">last run</span> ${esc(j.summary || "finished")} ${j.has_report ? `<a href="/api/autopilot/report/${j.id}" target="_blank">Open the report</a>` : ""}</p>${tags(j.needs_you, "needs")}${tags(j.problems, "bad")}`;
    else if (j && (j.status === "failed" || j.status === "cancelled")) body += `<p><span class="tag bad">last run ${esc(j.status)}</span> ${esc((j.error && j.error.message) || "")}</p>`;
  }
  box.innerHTML = `<h2>Autopilot</h2>${body}<div id="ap-msg" class="help"></div>`;
  const run = document.getElementById("ap-run"), stop = document.getElementById("ap-cancel");
  if (run) run.onclick = async () => {
    run.disabled = true;
    try { await api("/api/autopilot/run", { method: "POST", body: {} }); apiForget(); dashAutopilot(box); } catch (e) { document.getElementById("ap-msg").innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; run.disabled = false; }
  };
  if (stop) stop.onclick = async () => { try { await api("/api/autopilot/cancel", { method: "POST", body: {} }); } catch (_) { /* already over */ } apiForget(); dashAutopilot(box); };
  if (j && j.active && document.body.contains(box)) _autoTimer = setTimeout(() => { apiForget(); dashAutopilot(box); }, 4000);
}
