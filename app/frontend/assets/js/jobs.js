"use strict";

let jobsPoll = null;

function jobTag(s) {
  const cls = s === "completed" ? "ok" : s === "failed" ? "bad" : s === "cancelled" ? "" : "warn";
  return `<span class="tag ${cls}">${esc(s)}</span>`;
}

async function renderJobs(view) {
  view.innerHTML = `
    <div class="panel"><h2>Waiting for your approval</h2><div class="help">Forge pauses before anything risky, such as moving files. Approve or decline here.</div><div id="jb-approvals"></div></div>
    <div class="panel"><div class="toolbar"><h2 style="margin:0">Tasks</h2>
      <select id="jb-status"><option value="">any status</option>${["queued", "slicing", "calculating", "awaiting_approval", "paused", "completed", "failed", "cancelled"].map((s) => `<option>${s}</option>`).join("")}</select>
      <label><input type="checkbox" id="jb-top" checked> hide sub-steps</label></div>
      <div id="jb-list"></div></div>`;
  document.getElementById("jb-status").onchange = jobsLoad;
  document.getElementById("jb-top").onchange = jobsLoad;
  await jobsLoad();
}

async function jobsLoad() {
  clearTimeout(jobsPoll);
  const list = document.getElementById("jb-list");
  if (!list) return;
  const st = document.getElementById("jb-status").value, top = document.getElementById("jb-top").checked;
  const [{ items }, ap] = await Promise.all([
    api(`/api/jobs?limit=100${st ? "&status=" + st : ""}${top ? "&top_level=true" : ""}`), api("/api/approvals")]);
  document.getElementById("jb-approvals").innerHTML = ap.items.map(approvalCard).join("") || '<div class="muted">Nothing is waiting for you.</div>';
  document.querySelectorAll("#jb-approvals [data-ap]").forEach((b) => b.onclick = async () => {
    try { await api(`/api/approvals/${b.dataset.ap}/${b.dataset.ok === "1" ? "approve" : "reject"}`, { method: "POST", body: apBody(b) }); } catch (e) { alert(e.message); }
    jobsLoad();
  });
  if (!items.length) { list.innerHTML = '<div class="muted">Nothing has run yet. Tasks appear here when you scan for files, update from Shopify or slice something.</div>'; return; }
  list.innerHTML = `<table><thead><tr><th>#</th><th>Task</th><th>Status</th><th>Stage</th><th>Progress</th><th>Started</th><th></th></tr></thead><tbody>` +
    items.map((j) => `<tr><td>${j.id}</td><td>${esc(j.description || j.task_type)}</td><td>${jobTag(j.status)}</td><td>${esc(j.current_stage || "-")}</td>
      <td><progress max="1" value="${j.progress || 0}"></progress></td><td>${fmtDate(j.created_at)}</td>
      <td><a href="#jobs" data-j="${j.id}">Details</a></td></tr>`).join("") + "</tbody></table>";
  list.querySelectorAll("[data-j]").forEach((a) => a.onclick = (e) => { e.preventDefault(); jobDetail(Number(a.dataset.j)); });
  if (items.some((j) => !["completed", "failed", "cancelled"].includes(j.status))) jobsPoll = setTimeout(jobsLoad, 2000);
}

async function jobDetail(id) {
  const j = await api(`/api/jobs/${id}`);
  const drawer = document.getElementById("drawer");
  document.getElementById("drawer-title").textContent = `Job #${j.id}: ${j.description || j.task_type}`;
  const can = (s) => ({ cancel: !["completed", "failed", "cancelled"].includes(s), pause: ["queued", "slicing", "awaiting_approval"].includes(s),
    resume: s === "paused", retry: s === "failed" });
  const c = can(j.status);
  document.getElementById("drawer-body").innerHTML = `
    <div>${jobTag(j.status)} ${j.error ? `<span class="tag bad">${esc(j.error.message)}</span>` : ""}</div>
    <div class="toolbar">${c.cancel ? '<button data-act="cancel" class="ghost">Cancel</button>' : ""}${c.pause ? '<button data-act="pause" class="ghost">Pause</button>' : ""}
      ${c.resume ? '<button data-act="resume">Resume</button>' : ""}${c.retry ? '<button data-act="retry">Retry (keeps finished stages)</button>' : ""}
      <a href="/api/jobs/${j.id}/export">Download JSON</a></div>
    <h3>Stages</h3>${Object.entries(j.checkpoints || {}).map(([k, v]) => `<div>${esc(k)}: ${esc(v.state)}</div>`).join("") || '<div class="muted">none yet</div>'}
    ${j.children && j.children.length ? `<h3>Child jobs</h3>${j.children.map((x) => `<div>#${x.id} ${esc(x.description)} ${jobTag(x.status)}</div>`).join("")}` : ""}
    <h3>Result</h3><pre>${esc(JSON.stringify(j.result, null, 2))}</pre>
    <h3>Events</h3><pre>${esc((j.events || []).map((e) => `${e.at}  ${e.message}`).join("\n"))}</pre>`;
  document.querySelectorAll("#drawer-body [data-act]").forEach((b) => b.onclick = async () => {
    try { await api(`/api/jobs/${id}/${b.dataset.act}`, { method: "POST", body: {} }); } catch (e) { alert(e.message); }
    jobDetail(id); jobsLoad();
  });
  drawer.hidden = false;
}
