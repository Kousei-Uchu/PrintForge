"use strict";

let agentPoll = null;
let agentSession = null;

function apBody(b) {
  const n = b.closest(".approval")?.querySelector(".ap-note")?.value.trim();
  return n ? { note: n } : {};
}

function approvalCard(a) {
  const d = a.details || {};
  const ask = a.action === "ask_owner";
  return `<div class="approval"><b>${ask ? "The assistant has a question" : "Approval needed"}</b> <span class="tag warn">${esc(a.action)}</span>
    <div>${esc(a.summary)}</div>
    <input class="ap-note" style="width:100%;margin:6px 0" placeholder="${ask ? "Type your answer, then press Answer" : "Optional note for the assistant"}">
    <details><summary>Details</summary><pre>${esc(JSON.stringify(d, null, 2))}</pre></details>
    <div class="toolbar"><button data-ap="${a.id}" data-ok="1">${ask ? "Answer" : "Approve"}</button>
      <button class="ghost" data-ap="${a.id}" data-ok="0">Decline</button></div></div>`;
}

function toolCallRow(c) {
  const cls = c.status === "succeeded" ? "ok" : ["failed", "denied", "rejected"].includes(c.status) ? "bad" : "warn";
  return `<details class="toolcall"><summary><span class="tag ${cls}">${esc(c.status)}</span> <code>${esc(c.tool_name)}</code></summary>
    <div class="muted">arguments</div><pre>${esc(JSON.stringify(c.arguments, null, 2))}</pre>
    ${c.error ? `<div class="muted">error</div><pre>${esc(c.error)}</pre>` : ""}
    ${c.result ? `<div class="muted">result (untrusted text may appear here)</div><pre>${esc(JSON.stringify(c.result, null, 2).slice(0, 4000))}</pre>` : ""}</details>`;
}

async function renderAgent(view) {
  view.innerHTML = `
    <div class="banner">Ask in plain English, for example <i>"which products have no 3D file?"</i> or <i>"how much filament did I use this week?"</i>.
      It can't change Shopify, delete your files or start a print. Anything risky waits for your approval first.</div>
    <div class="panel"><div id="ag-status"></div></div>
    <div class="agent-grid">
      <div class="panel"><h2>Conversations</h2><button class="primary" id="ag-new">New conversation</button><div id="ag-sessions"></div></div>
      <div class="panel"><div id="ag-chat" class="chat"></div>
        <div id="ag-pending"></div>
        <div class="toolbar"><textarea id="ag-input" rows="2" placeholder="Ask about products, files, slicing or costs..." style="flex:1"></textarea>
          <button id="ag-send">Send</button><button id="ag-cancel" class="ghost" hidden>Stop</button></div>
        <div id="ag-msg" class="muted"></div></div>
    </div>
    <div class="panel"><details class="more"><summary>Settings the assistant uses (advanced)</summary><div class="panel"><div id="ag-prefs"></div></div></details>`;
  document.getElementById("ag-new").onclick = () => { agentSession = null; agentLoad(); };
  document.getElementById("ag-send").onclick = agentSend;
  document.getElementById("ag-input").addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) agentSend(); });
  await Promise.all([agentStatus(), agentSessions(), agentLoad(), agentPrefs()]);
}

async function agentStatus() {
  const box = document.getElementById("ag-status");
  if (!box) return;
  const [st, m] = await Promise.all([api("/api/agent/status"), api("/api/agent/models")]);
  const o = st.ollama, p = st.tool_calling_probe;
  box.innerHTML = o.reachable
    ? `<div class="toolbar"><span class="dot ok"></span> <b>The AI helper is ready.</b>
        ${st.halt.halted ? `<span class="tag bad">PAUSED</span><button id="ag-resume">Turn the helper back on</button>` : ""}
        <span class="spacer"></span><span class="muted">${st.pending_approvals ? st.pending_approvals + " action(s) waiting for your approval" : ""}</span></div>
      <details class="more"><summary>Model and safety options</summary>
        <div class="toolbar"><label>Model <select id="ag-model">${m.models.map((x) => `<option ${x === m.selected ? "selected" : ""}>${esc(x)}</option>`).join("")}
          ${m.models.includes(m.selected) ? "" : `<option selected>${esc(m.selected)}</option>`}</select></label>
          <button id="ag-probe" class="ghost">Test that it can use Forge's tools</button>
          ${p ? `<span class="tag ${p.passed ? "ok" : "bad"}" title="${esc(p.detail || "")}">${p.passed ? "tools work" : "tools failed: " + esc(p.stage || "")}</span>` : '<span class="tag warn">not tested yet</span>'}
          ${st.halt.halted ? "" : `<button id="ag-stop" class="danger">Stop the helper now</button>`}</div>
        <div class="help">${st.tools} tools available. ${st.halt.halted ? esc(st.halt.reason || "") : "\"Stop\" blocks the helper from doing anything until you turn it back on."}</div></details>
      <div id="ag-probe-out" class="muted"></div>`
    : `<div class="toolbar"><span class="dot warn"></span> <b>The AI helper isn't running.</b></div>
      <div class="help">It needs a free program called Ollama running on this computer. Everything else in Forge works without it. Install Ollama, start it, then reload this page.</div>
      <details class="more"><summary>Technical details</summary><div class="muted">${esc(o.error || "")}</div>
        <div class="toolbar"><select id="ag-model" hidden></select></div></details>`;
  document.getElementById("ag-model").onchange = async (e) => {
    try { await api("/api/agent/model", { method: "PUT", body: { model: e.target.value } }); agentStatus(); }
    catch (err) { document.getElementById("ag-msg").textContent = err.message; agentStatus(); }
  };
  const probeBtn = document.getElementById("ag-probe");
  if (probeBtn) probeBtn.onclick = async () => {
    const out = document.getElementById("ag-probe-out");
    out.textContent = "Testing the model (can take a minute on a cold start)...";
    try { const r = await api("/api/agent/probe", { method: "POST" }); out.textContent = r.passed ? "Passed." : `Failed at ${r.stage}: ${r.detail}`; agentStatus(); }
    catch (err) { out.textContent = err.message; }
  };
  const stop = document.getElementById("ag-stop"), res = document.getElementById("ag-resume");
  if (stop) stop.onclick = async () => { await api("/api/agent/emergency-stop", { method: "POST" }); agentStatus(); agentLoad(); };
  if (res) res.onclick = async () => { await api("/api/agent/resume", { method: "POST" }); agentStatus(); };
}

async function agentSessions() {
  const box = document.getElementById("ag-sessions");
  if (!box) return;
  const { items } = await api("/api/agent/sessions");
  box.innerHTML = items.map((s) => `<div class="cand ${s.id === agentSession ? "sel" : ""}"><a href="#agent" data-s="${s.id}">${esc(s.title)}</a>
    <span class="muted">${s.messages} msgs</span></div>`).join("") || '<div class="muted">No conversations yet.</div>';
  box.querySelectorAll("[data-s]").forEach((a) => a.onclick = (e) => { e.preventDefault(); agentSession = Number(a.dataset.s); agentLoad(); agentSessions(); });
}

async function agentLoad() {
  clearTimeout(agentPoll);
  const chat = document.getElementById("ag-chat");
  if (!chat) return;
  if (!agentSession) { chat.innerHTML = '<div class="empty">Start a conversation below.</div>'; document.getElementById("ag-pending").innerHTML = ""; return; }
  const d = await api(`/api/agent/sessions/${agentSession}`);
  const byId = Object.fromEntries(d.tool_calls.map((c) => [c.id, c]));
  chat.innerHTML = d.messages.map((m) => {
    if (m.role === "tool") return "";
    const calls = m.tool_calls_json || m.tool_calls || [];
    const tcs = m.role === "assistant" && calls.length
      ? d.tool_calls.filter((c) => c.job_id === m.job_id && calls.some((x) => x.name === c.tool_name)).map(toolCallRow).join("") : "";
    return `<div class="msg ${esc(m.role)}"><div class="who">${m.role === "user" ? "You" : m.role === "assistant" ? "Assistant" : "Note"}</div>
      ${m.content ? `<div class="body">${esc(m.content)}</div>` : ""}${tcs}</div>`;
  }).join("");
  chat.scrollTop = chat.scrollHeight;
  const pend = document.getElementById("ag-pending");
  pend.innerHTML = d.pending_approvals.map(approvalCard).join("");
  pend.querySelectorAll("[data-ap]").forEach((b) => b.onclick = async () => {
    try { await api(`/api/approvals/${b.dataset.ap}/${b.dataset.ok === "1" ? "approve" : "reject"}`, { method: "POST", body: apBody(b) }); }
    catch (e) { document.getElementById("ag-msg").textContent = e.message; }
    agentLoad();
  });
  const j = d.active_job, cancel = document.getElementById("ag-cancel"), send = document.getElementById("ag-send");
  send.disabled = !!j;
  cancel.hidden = !j;
  cancel.onclick = async () => { await api(`/api/jobs/${j.id}/cancel`, { method: "POST" }); agentLoad(); };
  document.getElementById("ag-msg").textContent = j ? `Working... (${j.status})` : "";
  if (j) agentPoll = setTimeout(agentLoad, 1200);
  else agentSessions();
}

async function agentSend() {
  const input = document.getElementById("ag-input"), msg = input.value.trim();
  if (!msg) return;
  try {
    const r = await api("/api/agent/message", { method: "POST", body: { message: msg, session_id: agentSession } });
    agentSession = r.session_id; input.value = "";
    await agentSessions(); await agentLoad();
  } catch (e) { document.getElementById("ag-msg").textContent = e.message; }
}

async function agentPrefs() {
  const box = document.getElementById("ag-prefs");
  if (!box) return;
  const { preferences, allowed_keys } = await api("/api/agent/preferences");
  box.innerHTML = Object.keys(allowed_keys).map((k) => `<div class="cand"><code>${esc(k)}</code> = <span class="mono">${esc(JSON.stringify(preferences[k] ?? null))}</span>
    <span class="muted">${esc(allowed_keys[k])}</span>
    <button class="ghost" data-clear="${esc(k)}">Clear</button></div>`).join("");
  box.querySelectorAll("[data-clear]").forEach((b) => b.onclick = async () => { await api(`/api/agent/preferences/${b.dataset.clear}`, { method: "DELETE" }); agentPrefs(); });
}
