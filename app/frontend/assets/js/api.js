"use strict";

/** Escape untrusted text (filenames, paths, archive metadata) before inserting into HTML. */
function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function humanSize(n) {
  if (n === null || n === undefined) return "-";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let v = Number(n), i = 0;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return i === 0 ? `${v} B` : `${v.toFixed(1)} ${units[i]}`;
}

function fmtDate(iso) {
  if (!iso) return "-";
  const d = new Date(iso);
  return isNaN(d) ? esc(iso) : d.toLocaleString();
}

/* Requests (D61).
   - The same GET asked twice at the same moment is sent once and both callers get the answer (two panels on a page no longer double the load).
   - A GET can opt in to being remembered for a while: api(path, { ttl: 30000 }). Use it only for lists that rarely change (filaments, printers,
     slicer profiles). Anything that is polled or shows live state must not pass ttl.
   - Any change (POST, PUT, PATCH, DELETE) forgets everything remembered, so a page that saves and reloads never shows old data. */
const _apiMemo = new Map();       // path -> { at, ttl, value }
const _apiFlight = new Map();     // path -> Promise of the response in progress

function apiForget() { _apiMemo.clear(); }

// names this window, so it is not told about its own changes (live.js)
const FORGE_WINDOW = Math.random().toString(36).slice(2);

async function _apiSend(path, opts) {
  const res = await fetch(path, opts);
  let data = null;
  try { data = await res.json(); } catch (_) { /* empty body */ }
  if (!res.ok) {
    const detail = data && data.detail ? (typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail)) : res.statusText;
    throw new Error(detail);
  }
  return data;
}

async function api(path, options = {}) {
  const { ttl, ...rest } = options;
  const opts = { headers: { "Content-Type": "application/json", "X-Forge-Window": FORGE_WINDOW }, ...rest };
  if (opts.body && typeof opts.body !== "string") opts.body = JSON.stringify(opts.body);
  const method = (opts.method || "GET").toUpperCase();
  if (method !== "GET") {
    apiForget();
    const out = await _apiSend(path, opts);
    apiForget();                  // and again after the change has landed, in case a read slipped in between
    return out;
  }
  const hit = _apiMemo.get(path);
  if (hit && Date.now() - hit.at < hit.ttl) return structuredClone(hit.value);
  if (_apiFlight.has(path)) return structuredClone(await _apiFlight.get(path));
  const p = _apiSend(path, opts);
  _apiFlight.set(path, p);
  try {
    const value = await p;
    if (ttl) _apiMemo.set(path, { at: Date.now(), ttl, value });
    return structuredClone(value);
  } finally { _apiFlight.delete(path); }
}

/** A small picture of a model file, drawn on first use and then cached by the server and the browser. Empty for files that cannot be drawn. */
function assetThumb(a, cls = "thumb") {
  return /^\.?(stl|3mf|obj)$/i.test(a.extension || "")
    ? `<img class="${cls}" loading="lazy" decoding="async" alt="" src="/api/assets/${Number(a.id)}/thumbnail" onerror="this.remove()">` : "";
}

/** A product's downloaded photo, if there is one. */
function productThumb(id, cls = "thumb") {
  return `<img class="${cls}" loading="lazy" decoding="async" alt="" src="/api/matching/products/${Number(id)}/image" onerror="this.remove()">`;
}

/** Placeholder lines shown while a page loads, so the page does not jump. */
function skeleton(lines = 4) {
  return `<div class="skeleton" aria-busy="true">${"<div></div>".repeat(lines)}</div>`;
}
