"use strict";
// Scripts page (D60): an in-app Python editor that knows Forge's objects, runs scripts as a dry run first, and shows what they would do.

const scr = { api: null, run: null, timer: null, since: 0, name: "", saved: [], examples: [], code: "", checkTimer: null, diags: [], dryHash: null, tab: "output", el: {} };
const PY_KEYWORDS = new Set("and as assert break class continue def del elif else except finally for from global if import in is lambda not or pass raise return try while with yield True False None".split(" "));
const PY_BUILTINS = new Set("print len range sorted enumerate zip list dict set tuple str int float bool min max sum any all abs round isinstance open map filter reversed".split(" "));
const STARTER = `# A script. Press Ctrl+Enter for a dry run: nothing is changed until you press Apply.
for a in assets.sources().where(ext="3mf"):
    log(a.filename, a.origin_app, a.origin_version)
`;

function scrHash(s) { let h = 5381; for (let i = 0; i < s.length; i++) h = ((h << 5) + h + s.charCodeAt(i)) | 0; return String(h); }

// ---- syntax colours + problem underlines ------------------------------------------------------------------------------------------------------
function scrTokens(line, inTriple) {
  const toks = []; let i = 0; const n = line.length;
  if (inTriple) { const e = line.indexOf(inTriple); if (e < 0) return { toks: [[0, n, "str"]], triple: inTriple }; toks.push([0, e + 3, "str"]); i = e + 3; inTriple = null; }
  while (i < n) {
    const c = line[i];
    if (c === "#") { toks.push([i, n, "com"]); break; }
    if (c === '"' || c === "'") {
      const q3 = line.substr(i, 3);
      if (q3 === '"""' || q3 === "'''") { const e = line.indexOf(q3, i + 3); if (e < 0) { toks.push([i, n, "str"]); return { toks, triple: q3 }; } toks.push([i, e + 3, "str"]); i = e + 3; continue; }
      let j = i + 1; while (j < n && line[j] !== c) { if (line[j] === "\\") j++; j++; } toks.push([i, Math.min(n, j + 1), "str"]); i = j + 1; continue;
    }
    if (/[0-9]/.test(c)) { let j = i; while (j < n && /[0-9._]/.test(line[j])) j++; toks.push([i, j, "num"]); i = j; continue; }
    if (/[A-Za-z_]/.test(c)) {
      let j = i; while (j < n && /\w/.test(line[j])) j++;
      const w = line.slice(i, j);
      toks.push([i, j, PY_KEYWORDS.has(w) ? "kw" : (PY_BUILTINS.has(w) ? "bi" : (line[i - 1] === "." ? "attr" : (["forge", "assets", "projects", "products", "filaments", "printers", "queue", "files", "sql", "log", "table", "progress"].includes(w) ? "app" : "id")))]);
      i = j; continue;
    }
    i++;
  }
  return { toks, triple: inTriple };
}

function scrRender(code, diags) {
  const lines = code.split("\n"); let triple = null; const out = [];
  lines.forEach((line, idx) => {
    const r = scrTokens(line, triple); triple = r.triple;
    const marks = diags.filter((d) => d.line - 1 === idx);
    const cuts = new Set([0, line.length]);
    r.toks.forEach(([s, e]) => { cuts.add(s); cuts.add(e); });
    marks.forEach((d) => { cuts.add(Math.min(line.length, d.col)); cuts.add(Math.min(line.length, Math.max(d.end_col, d.col + 1))); });
    const pts = [...cuts].sort((a, b) => a - b); let html = "";
    for (let k = 0; k < pts.length - 1; k++) {
      const s = pts[k], e = pts[k + 1]; if (e <= s) continue;
      const tok = r.toks.find(([ts, te]) => ts <= s && te >= e); const mk = marks.find((d) => d.col <= s && Math.max(d.end_col, d.col + 1) >= e);
      const cls = [tok ? "t-" + tok[2] : "", mk ? "sq-" + mk.severity : ""].filter(Boolean).join(" ");
      html += cls ? `<span class="${cls}" ${mk ? `title="${esc(mk.message)}"` : ""}>${esc(line.slice(s, e))}</span>` : esc(line.slice(s, e));
    }
    out.push(html || " ");
  });
  return out.join("\n") + "\n";
}

// ---- what a name holds, for completion ---------------------------------------------------------------------------------------------------------
function scrElem(t) { return t === "AssetList" ? "Asset" : (t && t.startsWith("list:") ? t.slice(5) : ""); }

function scrMembers(type) {
  const A = scr.api; if (!A) return [];
  if (type === "forge") return [...Object.keys(A.namespaces).map((n) => ({ name: n, kind: "module", doc: A.namespaces[n].doc.split("\n")[0], signature: "" })), ...A.functions.map((f) => ({ ...f, kind: "function" }))];
  if (type && type.startsWith("ns:")) return A.namespaces[type.slice(3)]?.members || [];
  return A.types[type]?.members || [];
}

function scrTypeOf(expr, env) {
  const A = scr.api; if (!A) return "";
  const parts = []; let depth = 0, cur = "";
  for (const ch of expr.trim()) { if (ch === "(" || ch === "[") depth++; if (ch === ")" || ch === "]") depth--; if (ch === "." && depth === 0) { parts.push(cur); cur = ""; } else cur += ch; }
  parts.push(cur);
  let t = ""; const head = parts[0].trim().replace(/[\(\[].*$/s, "");
  const idx = /\[[^\]]*\]\s*$/.test(parts[0]) && !/\(/.test(parts[0]);
  if (head === "forge") t = "forge"; else if (A.namespaces[head]) t = "ns:" + head; else t = env[head] || "";
  if (idx) t = scrElem(t);
  for (const p of parts.slice(1)) {
    if (!t) return "";
    const name = p.trim().replace(/[\(\[].*$/s, "");
    if (t === "forge") t = A.namespaces[name] ? "ns:" + name : "";
    else { const m = scrMembers(t).find((x) => x.name === name); t = m ? (m.returns || "") : ""; }
    if (/\[[^\]]*\]\s*$/.test(p) && !/\(/.test(p)) t = scrElem(t);
  }
  return t;
}

function scrEnv(code) {
  const env = {};
  code.split("\n").forEach((ln) => {
    let m = ln.match(/^\s*(\w+)\s*=\s*(.+?)\s*$/); if (m && !/^\s*\w+\s*==/.test(ln)) env[m[1]] = scrTypeOf(m[2], env);
    m = ln.match(/^\s*for\s+(\w+)\s+in\s+(.+?)\s*:\s*$/); if (m) env[m[1]] = scrElem(scrTypeOf(m[2], env));
    for (const c of ln.matchAll(/for\s+(\w+)\s+in\s+([\w\.\(\)=",' ]+?)(?=\s+if\b|\s*[\]\)\}])/g)) env[c[1]] = scrElem(scrTypeOf(c[2], env));
    for (const l of ln.matchAll(/lambda\s+(\w+)\s*:/g)) env[l[1]] = "Asset";
  });
  return env;
}

function scrCompletions(code, pos) {
  const A = scr.api; if (!A) return null;
  const before = code.slice(0, pos); const lineStart = before.lastIndexOf("\n") + 1; const line = before.slice(lineStart);
  const env = scrEnv(before);
  let m = line.match(/([A-Za-z_][\w\.\(\)\[\]"', =]*?)\.(\w*)$/);
  if (m && !/["'][^"']*$/.test(line.slice(0, line.length - m[0].length + m[1].length))) {
    const t = scrTypeOf(m[1], env); const items = scrMembers(t);
    if (items.length) { const pre = m[2].toLowerCase(); return { from: pos - m[2].length, items: items.filter((x) => x.name.toLowerCase().startsWith(pre)).slice(0, 60) }; }
    return null;
  }
  // inside where( / exclude(: offer asset fields and field__lookups
  const open = line.lastIndexOf("(");
  m = line.match(/(\w[\w]*)$/);
  const word = m ? m[1] : "";
  if (open >= 0 && /\.(where|exclude)\($|\.(where|exclude)\([^)]*[,\s]$|\.(where|exclude)\([^)]*[,\(\s]\w*$/.test(line) && !/[=]\s*\w*$/.test(line)) {
    const fields = Object.entries(A.asset_fields).map(([k, d]) => ({ name: k + "=", kind: "field", doc: d, signature: "" }));
    if (word.includes("__")) { const f = word.split("__")[0]; return { from: pos - word.length, items: A.lookups.map((l) => ({ name: `${f}__${l}=`, kind: "lookup", doc: "", signature: "" })).filter((x) => x.name.startsWith(word)) }; }
    return { from: pos - word.length, items: fields.filter((x) => x.name.startsWith(word)) };
  }
  if (word.length >= 2 || (word.length >= 1 && /^\s*$/.test(line.slice(0, line.length - word.length)))) {
    const names = new Set([...A.globals, ...Object.keys(env), ...PY_KEYWORDS, ...PY_BUILTINS]);
    const items = [...names].filter((n) => n.toLowerCase().startsWith(word.toLowerCase()) && n !== word).sort().slice(0, 40).map((n) => ({ name: n, kind: A.globals.includes(n) ? (A.namespaces[n] ? "module" : "function") : (env[n] !== undefined ? "variable" : "keyword"), doc: A.namespaces[n]?.doc.split("\n")[0] || "", signature: "" }));
    return items.length ? { from: pos - word.length, items } : null;
  }
  return null;
}

function scrSignature(code, pos) {
  const A = scr.api; if (!A) return "";
  const before = code.slice(0, pos); let depth = 0, i = before.length - 1;
  for (; i >= 0; i--) { const c = before[i]; if (c === ")") depth++; else if (c === "(") { if (depth === 0) break; depth--; } else if (c === "\n") return ""; }
  if (i < 0) return "";
  const callee = before.slice(0, i).match(/([A-Za-z_][\w\.\(\)\[\]"', =]*)$/); if (!callee) return "";
  const parts = callee[1].split("."); const name = parts.pop(); const owner = parts.join(".");
  const t = owner ? scrTypeOf(owner, scrEnv(before)) : "forge";
  const m = scrMembers(t).find((x) => x.name === name && x.kind !== "field"); if (!m) return "";
  return `${m.name}${m.signature}${m.doc ? "  -  " + m.doc.split("\n")[0] : ""}`;
}

// ---- the page ---------------------------------------------------------------------------------------------------------------------------------
async function renderScripts(view) {
  view.innerHTML = `<div class="scr">
    <aside class="scr-side"><div class="toolbar"><button id="s-new">New</button></div>
      <h3>Saved</h3><div id="s-saved" class="muted">none yet</div>
      <h3>Examples</h3><div id="s-examples"></div>
      <h3>Reference</h3><input id="s-find" placeholder="Search the reference" size="20"><div id="s-ref" class="scr-ref"></div></aside>
    <section class="scr-main">
      <div class="toolbar"><b id="s-title">Untitled script</b>
        <button class="primary" id="s-dry" title="Ctrl+Enter. Checks every action and changes nothing.">Dry run</button>
        <button id="s-apply" title="Carries out the actions. Enabled after a dry run of this exact script.">Apply</button>
        <button class="ghost" id="s-stop" hidden>Stop</button>
        <label>Time limit <input id="s-timeout" type="number" value="300" min="5" max="21600" style="width:70px"> s</label>
        <button class="ghost" id="s-save" title="Ctrl+S">Save</button>
        <span id="s-state" class="muted"></span></div>
      <div class="ed"><pre class="ed-gutter" id="s-gutter" aria-hidden="true"></pre>
        <div class="ed-wrap"><pre class="ed-hl" id="s-hl" aria-hidden="true"></pre>
          <textarea id="s-ta" class="ed-ta" spellcheck="false" autocapitalize="off" autocomplete="off" aria-label="Script code"></textarea>
          <ul class="ed-ac" id="s-ac" role="listbox" hidden></ul></div></div>
      <div class="ed-hint muted" id="s-hint">Ctrl+Space completes, Ctrl+Enter dry run, Ctrl+S saves, Ctrl+/ comments, Tab indents.</div>
      <div class="tabs"><button class="tab" data-t="output">Output</button><button class="tab" data-t="actions">What it does</button><button class="tab" data-t="problems">Problems</button></div>
      <div id="s-panel" class="scr-panel"></div>
    </section></div>`;
  const $ = (id) => document.getElementById(id);
  scr.el = { ta: $("s-ta"), hl: $("s-hl"), gutter: $("s-gutter"), ac: $("s-ac"), panel: $("s-panel"), state: $("s-state"), hint: $("s-hint") };
  if (!scr.api) { try { scr.api = await api("/api/scripts/api"); } catch (e) { view.innerHTML = `<div class="empty">${esc(e.message)}</div>`; return; } }
  scr.el.ta.value = scr.code || STARTER; scr.code = scr.el.ta.value;
  const redraw = () => { scr.el.hl.innerHTML = scrRender(scr.el.ta.value, scr.diags); const n = scr.el.ta.value.split("\n").length; scr.el.gutter.innerHTML = Array.from({ length: n }, (_, i) => { const d = scr.diags.find((x) => x.line === i + 1); return d ? `<span class="g-${d.severity}" title="${esc(d.message)}">${i + 1}</span>` : String(i + 1); }).join("\n") + "\n"; scr.el.hl.scrollTop = scr.el.ta.scrollTop; scr.el.gutter.scrollTop = scr.el.ta.scrollTop; scr.el.hl.scrollLeft = scr.el.ta.scrollLeft; };
  scr.redraw = redraw;
  scr.el.ta.addEventListener("scroll", () => { scr.el.hl.scrollTop = scr.el.ta.scrollTop; scr.el.hl.scrollLeft = scr.el.ta.scrollLeft; scr.el.gutter.scrollTop = scr.el.ta.scrollTop; });
  scr.el.ta.addEventListener("input", () => { scr.code = scr.el.ta.value; redraw(); scrScheduleCheck(); scrComplete(false); scrUpdateButtons(); });
  scr.el.ta.addEventListener("keydown", scrKey);
  scr.el.ta.addEventListener("click", () => { scrHide(); scrHint(); });
  scr.el.ta.addEventListener("keyup", (e) => { if (!["ArrowDown", "ArrowUp", "Enter", "Tab", "Escape"].includes(e.key)) scrHint(); });
  $("s-dry").onclick = () => scrStart("dry"); $("s-apply").onclick = () => scrStart("apply"); $("s-stop").onclick = scrStop; $("s-save").onclick = scrSave;
  $("s-new").onclick = () => { scr.name = ""; scr.code = STARTER; scr.el.ta.value = STARTER; $("s-title").textContent = "Untitled script"; scr.dryHash = null; redraw(); scrScheduleCheck(); scrUpdateButtons(); };
  $("s-find").oninput = (e) => scrRef(e.target.value);
  document.querySelectorAll(".tab").forEach((b) => b.onclick = () => { scr.tab = b.dataset.t; scrPanel(); });
  await scrLoadLists(); scrRef(""); redraw(); scrCheck(); scrUpdateButtons(); scrPanel();
  if (scr.run && scr.run.state === "running") scrPoll();
}

async function scrLoadLists() {
  const [s, e] = await Promise.all([api("/api/scripts"), api("/api/scripts/examples")]);
  scr.saved = s.items; scr.examples = e.items;
  document.getElementById("s-saved").innerHTML = s.items.length ? s.items.map((x) => `<div class="scr-item"><a href="#" data-load="${x.id}">${esc(x.name)}</a> <button class="ghost" data-del="${x.id}" title="Delete this saved script" aria-label="Delete ${esc(x.name)}">x</button></div>`).join("") : "none yet";
  document.getElementById("s-examples").innerHTML = e.items.map((x, i) => `<div class="scr-item"><a href="#" data-ex="${i}" title="${esc(x.description)}">${esc(x.name)}</a></div>`).join("");
  document.querySelectorAll("[data-load]").forEach((a) => a.onclick = async (ev) => { ev.preventDefault(); const r = await api(`/api/scripts/saved/${a.dataset.load}`); scrOpen(r.name, r.code); });
  document.querySelectorAll("[data-del]").forEach((b) => b.onclick = async () => { if (confirm("Delete this saved script?")) { await api(`/api/scripts/saved/${b.dataset.del}`, { method: "DELETE" }); scrLoadLists(); } });
  document.querySelectorAll("[data-ex]").forEach((a) => a.onclick = (ev) => { ev.preventDefault(); const x = scr.examples[Number(a.dataset.ex)]; scrOpen("", x.code, x.name + " (example)"); });
}

function scrOpen(name, code, title) {
  scr.name = name; scr.code = code; scr.el.ta.value = code; scr.dryHash = null;
  document.getElementById("s-title").textContent = title || name || "Untitled script";
  scr.redraw(); scrCheck(); scrUpdateButtons();
}

function scrRef(q) {
  const A = scr.api, box = document.getElementById("s-ref"); const ql = (q || "").toLowerCase();
  const sect = (title, items) => { const f = items.filter((m) => !ql || m.name.toLowerCase().includes(ql) || (m.doc || "").toLowerCase().includes(ql)); return f.length ? `<details ${ql ? "open" : ""}><summary>${esc(title)}</summary>${f.map((m) => `<div class="ref-item" title="${esc(m.doc || "")}"><code>${esc(m.name + (m.signature || ""))}</code><div class="muted">${esc((m.doc || "").split("\n")[0])}</div></div>`).join("")}</details>` : ""; };
  box.innerHTML = Object.entries(A.namespaces).map(([n, v]) => sect(n + "  (" + (v.doc.split("\n")[0] || "") + ")", v.members.map((m) => ({ ...m, name: n + "." + m.name })))).join("")
    + Object.entries(A.types).map(([n, v]) => sect(n, v.members)).join("") + sect("functions", A.functions);
}

function scrScheduleCheck() { clearTimeout(scr.checkTimer); scr.checkTimer = setTimeout(scrCheck, 450); }
async function scrCheck() {
  const code = scr.el.ta ? scr.el.ta.value : scr.code;
  try { scr.diags = (await api("/api/scripts/check", { method: "POST", body: { code } })).diagnostics; } catch (e) { return; }
  if (scr.el.ta && scr.el.ta.value === code) { scr.redraw(); if (scr.tab === "problems") scrPanel(); }
}

function scrUpdateButtons() {
  const running = scr.run && scr.run.state === "running"; const syntaxErr = scr.diags.some((d) => d.severity === "error" && d.message.startsWith("Syntax"));
  document.getElementById("s-dry").disabled = running || syntaxErr;
  const ap = document.getElementById("s-apply"); const same = scr.dryHash === scrHash(scr.el.ta.value);
  ap.disabled = running || syntaxErr || !same; ap.title = same ? "Carries out the actions of the last dry run" : "Run a dry run of this exact script first";
  document.getElementById("s-stop").hidden = !running;
}

async function scrStart(mode) {
  const code = scr.el.ta.value;
  if (mode === "apply") {
    const n = (scr.run && scr.run.summary && scr.run.summary.actions) || 0;
    if (!confirm(`Apply this script?\n\nThe dry run planned ${n} action(s). They will now be carried out. File moves are journalled and can be undone; nothing is ever deleted by Forge.\n\nPlain Python in the script (open, os, shutil ...) is not covered by the dry run.`)) return;
  }
  try { scr.run = await api("/api/scripts/run", { method: "POST", body: { code, mode, timeout: Number(document.getElementById("s-timeout").value) || 300, name: scr.name || undefined } }); }
  catch (e) { scr.el.state.innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; return; }
  scr.since = 0; scr.run.lines = []; scr.tab = "output"; scr.lastMode = mode; scr.runCode = code; scrUpdateButtons(); scrPanel(); scrPoll();
}

async function scrStop() { if (scr.run) await api(`/api/scripts/runs/${scr.run.id}/cancel`, { method: "POST", body: {} }); }

async function scrPoll() {
  clearTimeout(scr.timer);
  if (!scr.run) return;
  let r; try { r = await api(`/api/scripts/runs/${scr.run.id}?since=${scr.since}`); } catch (e) { return; }
  const lines = (scr.run.lines || []).concat(r.lines); scr.since = r.next; scr.run = { ...r, lines };
  if (r.state === "done" && scr.lastMode === "dry" && !(r.error)) scr.dryHash = scrHash(scr.runCode || "");
  scr.el.state.innerHTML = scrStateTag(r); scrUpdateButtons(); scrPanel();
  if (r.state === "running") scr.timer = setTimeout(scrPoll, 500); else { scrLoadLists(); }
}

function scrStateTag(r) {
  const t = { running: ["", "running..."], done: ["ok", r.mode === "dry" ? "dry run finished" : "applied"], failed: ["bad", "stopped by an error"], timeout: ["bad", "stopped: time limit"], cancelled: ["warn", "stopped by you"] }[r.state] || ["", r.state];
  return `<span class="tag ${t[0]}">${esc(t[1])}</span> <span class="muted">${r.seconds}s</span>`;
}

function scrPanel() {
  const p = scr.el.panel; if (!p) return;
  document.querySelectorAll(".tab").forEach((b) => b.classList.toggle("active", b.dataset.t === scr.tab));
  const r = scr.run;
  if (scr.tab === "problems") {
    p.innerHTML = scr.diags.length ? `<ul class="scr-problems">${scr.diags.map((d) => `<li class="${d.severity}"><a href="#" data-goto="${d.line}">line ${d.line}</a> ${esc(d.message)}</li>`).join("")}</ul>` : '<div class="muted">No problems found.</div>';
    p.querySelectorAll("[data-goto]").forEach((a) => a.onclick = (e) => { e.preventDefault(); scrGoto(Number(a.dataset.goto)); });
  } else if (!r) { p.innerHTML = '<div class="muted">Nothing has run yet. Dry run (Ctrl+Enter) shows what the script would do without changing anything.</div>'; }
  else if (scr.tab === "output") {
    const pr = r.progress && r.state === "running" ? `<progress value="${r.progress.done}" max="${r.progress.total || 1}"></progress> ${esc(r.progress.label || "")} ${r.progress.done}/${r.progress.total}` : "";
    p.innerHTML = `${pr}<pre class="scr-out">${esc((r.lines || []).join("\n")) || (r.state === "running" ? "running..." : "(no output)")}</pre>
      ${r.summary ? `<div class="muted">${r.summary.actions} action(s): ${r.summary.ok} ${r.mode === "dry" ? "would work" : "done"}, ${r.summary.refused} refused. Batch <code>${esc(r.batch)}</code>${r.mode === "dry" ? "" : ""}</div>` : ""}`;
    const o = p.querySelector(".scr-out"); o.scrollTop = o.scrollHeight;
  } else {
    const ops = r.ops || [];
    const bad = ops.filter((o) => !o.ok);
    p.innerHTML = !ops.length ? '<div class="muted">The script has not asked to change anything.</div>' : `<div>${ops.length} action(s) ${r.mode === "dry" ? "planned (nothing changed)" : "carried out"}: ${ops.length - bad.length} ok${bad.length ? `, <span class="tag bad">${bad.length} refused</span>` : ""}
      ${r.mode === "apply" && ops.some((o) => o.to) ? ` <button class="ghost" id="s-undo" title="Put back every file this run moved">Undo this run's file moves</button>` : ""}</div>
      <table><thead><tr><th>#</th><th>Action</th><th></th></tr></thead><tbody>${ops.slice(0, 1000).map((o, i) => `<tr class="${o.ok ? "" : "bad"}"><td>${i + 1}</td><td>${esc(o.text || o.op)}</td><td>${o.ok ? "" : '<span class="tag bad">refused</span>'}</td></tr>`).join("")}</tbody></table>${ops.length > 1000 ? `<div class="muted">first 1000 shown</div>` : ""}`;
    const u = document.getElementById("s-undo"); if (u) u.onclick = async () => { if (!confirm("Put back every file this run moved?")) return; scr.run = await api("/api/scripts/run", { method: "POST", body: { code: `files.undo("${r.batch}")`, mode: "apply", timeout: 120 } }); scr.since = 0; scr.run.lines = []; scr.lastMode = "apply"; scr.tab = "output"; scrPoll(); };
  }
}

function scrGoto(line) {
  const ta = scr.el.ta; const lines = ta.value.split("\n"); let pos = 0; for (let i = 0; i < line - 1; i++) pos += lines[i].length + 1;
  ta.focus(); ta.setSelectionRange(pos, pos + (lines[line - 1] || "").length); ta.scrollTop = Math.max(0, (line - 4) * 20);
}

async function scrSave() {
  let name = scr.name || prompt("Name this script"); if (!name) return;
  try { await api("/api/scripts", { method: "PUT", body: { name, code: scr.el.ta.value } }); scr.name = name; document.getElementById("s-title").textContent = name; scrLoadLists(); scr.el.state.innerHTML = '<span class="tag ok">saved</span>'; } catch (e) { scr.el.state.innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; }
}

// ---- keyboard + completion popup ---------------------------------------------------------------------------------------------------------------
function scrKey(e) {
  const ta = scr.el.ta; const ac = scr.el.ac;
  if (!ac.hidden) {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); scr.acIdx = (scr.acIdx + (e.key === "ArrowDown" ? 1 : -1) + scr.acItems.length) % scr.acItems.length; scrAcDraw(); return; }
    if (e.key === "Enter" || e.key === "Tab") { e.preventDefault(); scrAccept(scr.acIdx); return; }
    if (e.key === "Escape") { e.preventDefault(); scrHide(); return; }
  }
  const ctrl = e.ctrlKey || e.metaKey;
  if (ctrl && e.key === "Enter") { e.preventDefault(); if (!document.getElementById("s-dry").disabled) scrStart("dry"); return; }
  if (ctrl && e.key.toLowerCase() === "s") { e.preventDefault(); scrSave(); return; }
  if (ctrl && e.code === "Space") { e.preventDefault(); scrComplete(true); return; }
  if (ctrl && e.key === "/") { e.preventDefault(); scrToggleComment(); return; }
  const v = ta.value, s = ta.selectionStart, en = ta.selectionEnd;
  const edit = (text, a, b, selA, selB) => { ta.setRangeText(text, a, b, "end"); ta.setSelectionRange(selA ?? ta.selectionStart, selB ?? selA ?? ta.selectionStart); ta.dispatchEvent(new Event("input")); };
  if (e.key === "Tab") {
    e.preventDefault();
    if (s !== en && v.slice(s, en).includes("\n")) { const ls = v.lastIndexOf("\n", s - 1) + 1; const block = v.slice(ls, en); const out = e.shiftKey ? block.replace(/^( {1,4})/gm, "") : block.replace(/^/gm, "    "); ta.setRangeText(out, ls, en, "select"); ta.dispatchEvent(new Event("input")); }
    else if (e.shiftKey) { const ls = v.lastIndexOf("\n", s - 1) + 1; const m = v.slice(ls, s).match(/^ {1,4}/); if (m) { ta.setRangeText("", ls, ls + m[0].length, "end"); ta.dispatchEvent(new Event("input")); } }
    else edit("    ", s, en);
    return;
  }
  if (e.key === "Enter" && !ctrl) {
    const ls = v.lastIndexOf("\n", s - 1) + 1; const line = v.slice(ls, s); const indent = line.match(/^\s*/)[0]; const extra = /:\s*(#.*)?$/.test(line) ? "    " : "";
    e.preventDefault(); edit("\n" + indent + extra, s, en); return;
  }
  const pairs = { "(": ")", "[": "]", "{": "}", '"': '"', "'": "'" };
  if (pairs[e.key] && !ctrl) {
    if (s !== en) { e.preventDefault(); ta.setRangeText(e.key + v.slice(s, en) + pairs[e.key], s, en, "end"); ta.dispatchEvent(new Event("input")); return; }
    if ((e.key === '"' || e.key === "'") && (/\w/.test(v[s - 1] || "") || v[s] === e.key)) { if (v[s] === e.key) { e.preventDefault(); ta.setSelectionRange(s + 1, s + 1); } return; }
    e.preventDefault(); edit(e.key + pairs[e.key], s, en, s + 1); return;
  }
  if ([")", "]", "}"].includes(e.key) && v[s] === e.key && s === en) { e.preventDefault(); ta.setSelectionRange(s + 1, s + 1); return; }
  if (e.key === "Backspace" && s === en && pairs[v[s - 1]] === v[s]) { e.preventDefault(); ta.setRangeText("", s - 1, s + 1, "end"); ta.dispatchEvent(new Event("input")); }
}

function scrToggleComment() {
  const ta = scr.el.ta, v = ta.value; const a = v.lastIndexOf("\n", ta.selectionStart - 1) + 1; let b = v.indexOf("\n", ta.selectionEnd); if (b < 0) b = v.length;
  const block = v.slice(a, b); const all = block.split("\n").every((l) => !l.trim() || l.trim().startsWith("#"));
  ta.setRangeText(block.split("\n").map((l) => (!l.trim() ? l : all ? l.replace(/^(\s*)# ?/, "$1") : l.replace(/^(\s*)/, "$1# "))).join("\n"), a, b, "select"); ta.dispatchEvent(new Event("input"));
}

function scrComplete(force) {
  const ta = scr.el.ta; const r = scrCompletions(ta.value, ta.selectionStart);
  if (!r || !r.items.length || (!force && r.items.length === 1 && ta.value.slice(r.from, ta.selectionStart) === r.items[0].name)) { scrHide(); return; }
  scr.acItems = r.items; scr.acFrom = r.from; scr.acIdx = 0; scrAcDraw();
}

function scrAcDraw() {
  const ac = scr.el.ac; ac.hidden = false;
  ac.innerHTML = scr.acItems.map((it, i) => `<li role="option" class="${i === scr.acIdx ? "sel" : ""}" data-i="${i}"><span class="k k-${esc(it.kind)}">${esc((it.kind || "")[0] || "")}</span><b>${esc(it.name)}</b><span class="muted">${esc(it.signature || "")}</span><div class="muted doc">${esc((it.doc || "").split("\n")[0])}</div></li>`).join("");
  ac.querySelectorAll("li").forEach((li) => li.onmousedown = (e) => { e.preventDefault(); scrAccept(Number(li.dataset.i)); });
  const ta = scr.el.ta; const before = ta.value.slice(0, ta.selectionStart); const lines = before.split("\n");
  ac.style.top = Math.min((lines.length) * 20 + 4 - ta.scrollTop, 260) + "px"; ac.style.left = Math.min(Math.max(8, (lines[lines.length - 1].length * 7.8) + 52 - ta.scrollLeft), 520) + "px";
  const sel = ac.querySelector("li.sel"); if (sel) sel.scrollIntoView({ block: "nearest" });
}

function scrAccept(i) {
  const it = scr.acItems[i], ta = scr.el.ta; if (!it) return;
  const isCall = it.kind === "method" || it.kind === "function"; const text = it.name + (isCall ? "(" : "");
  ta.setRangeText(text, scr.acFrom, ta.selectionStart, "end"); scrHide(); ta.dispatchEvent(new Event("input"));
}
function scrHide() { if (scr.el.ac) scr.el.ac.hidden = true; }
function scrHint() { if (scr.el.hint && scr.el.ta) scr.el.hint.textContent = scrSignature(scr.el.ta.value, scr.el.ta.selectionStart) || "Ctrl+Space completes, Ctrl+Enter dry run, Ctrl+S saves, Ctrl+/ comments, Tab indents."; }
