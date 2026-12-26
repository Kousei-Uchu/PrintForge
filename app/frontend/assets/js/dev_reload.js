"use strict";
// Dev-only live reload (active only when /api/dev/status exists, i.e. scripts/dev.bat).
// - CSS changes: hot-swap stylesheets, no reload (work preserved).
// - JS/HTML or server restart: save UI state, reload the page, restore state.
// This keeps the current screen (hash route) and preserves in-progress form work.
(() => {
  const POLL_MS = 1000;
  const KEY = "forge.dev.restore";
  let last = null;
  let timer = null;
  let reloading = false;

  function isDevStatus(url) {
    return fetch(url, { cache: "no-store" }).then((r) => (r.ok ? r.json() : null)).catch(() => null);
  }

  function saveFormState() {
    const fields = [];
    document.querySelectorAll("input, textarea, select").forEach((el, i) => {
      const id = el.id || el.name || null;
      // only persist fields we can safely identify
      if (!id) return;
      if (el.type === "password" || el.type === "file") return;
      const rec = { id, tag: el.tagName.toLowerCase(), type: el.type || "" };
      if (el.type === "checkbox" || el.type === "radio") rec.checked = !!el.checked;
      else rec.value = el.value;
      // for radios without unique id, skip ambiguous ones
      if (el.type === "radio" && !el.id) return;
      fields.push(rec);
    });
    return fields;
  }

  function snapshotState() {
    const snap = {
      t: Date.now(),
      href: location.href,
      hash: location.hash,
      scrollY: window.scrollY || 0,
      fields: saveFormState(),
      activeId: (document.activeElement && document.activeElement.id) || null,
      // app-specific transient state (small, serializable)
      asst: null,
      asl: null,
    };
    try {
      if (window.asst && typeof window.asst === "object") {
        const a = window.asst;
        snap.asst = {
          stage: a.stage || null,
          extra: a.extra || null,
          plate: a.plate ?? null,
          previewVariant: a.previewVariant ?? null,
          productId: a.product && a.product.id,
          assetId: a.asset && a.asset.asset_id,
          selected: a.selected instanceof Map ? [...a.selected.entries()] : null,
        };
      }
    } catch (_) { /* ignore */ }
    try {
      if (window.asl && typeof window.asl === "object") {
        const a = window.asl;
        snap.asl = {
          ref: a.ref, exclude: a.exclude instanceof Set ? [...a.exclude] : null,
          units: a.units, planOpen: a.planOpen, moreOpen: a.moreOpen,
          machine: a.machine, process: a.process, printer: a.printer, slicer: a.slicer,
        };
      }
    } catch (_) { /* ignore */ }
    try { sessionStorage.setItem(KEY, JSON.stringify(snap)); } catch (_) { /* ignore */ }
  }

  function restoreFormState(fields) {
    if (!Array.isArray(fields)) return;
    fields.forEach((rec) => {
      if (!rec || !rec.id) return;
      const el = document.getElementById(rec.id);
      if (!el) return;
      if (rec.type === "checkbox" || rec.type === "radio") {
        if (el.checked !== !!rec.checked) { el.checked = !!rec.checked; el.dispatchEvent(new Event("change", { bubbles: true })); }
      } else if (typeof rec.value === "string") {
        if (el.value !== rec.value) {
          el.value = rec.value;
          // don't spam input events for every field; dispatch change so listeners that persist on change see it
          el.dispatchEvent(new Event("input", { bubbles: true }));
          el.dispatchEvent(new Event("change", { bubbles: true }));
        }
      }
    });
  }

  function readSnapshot() {
    let raw;
    try { raw = sessionStorage.getItem(KEY); } catch (_) { return null; }
    if (!raw) return null;
    try { sessionStorage.removeItem(KEY); } catch (_) { /* ignore */ }
    let snap;
    try { snap = JSON.parse(raw); } catch (_) { return null; }
    if (!snap || (Date.now() - (snap.t || 0)) > 30000) return null; // stale
    return snap;
  }

  function applySnapshotGlobals(snap) {
    // Restore transient app state early so re-renders pick it up.
    try {
      if (snap.asst && window.asst && typeof window.asst === "object") {
        window.asst._devRestore = {
          productId: snap.asst.productId || null,
          stage: snap.asst.stage || null,
          extra: snap.asst.extra || null,
          plate: snap.asst.plate ?? null,
          previewVariant: snap.asst.previewVariant ?? null,
          selected: Array.isArray(snap.asst.selected) ? snap.asst.selected : null,
          assetId: snap.asst.assetId || null,
        };
        if (snap.asst.extra !== undefined) window.asst.extra = snap.asst.extra;
        if (snap.asst.previewVariant !== undefined) window.asst.previewVariant = snap.asst.previewVariant;
      }
    } catch (_) { /* ignore */ }
    try {
      if (snap.asl && window.asl && typeof window.asl === "object") {
        const a = window.asl, s = snap.asl;
        if (s.ref !== undefined) a.ref = s.ref;
        if (Array.isArray(s.exclude)) a.exclude = new Set(s.exclude);
        if (s.units !== undefined) a.units = s.units;
        if (s.planOpen !== undefined) a.planOpen = s.planOpen;
        if (s.moreOpen !== undefined) a.moreOpen = s.moreOpen;
      }
    } catch (_) { /* ignore */ }
  }

  function restoreSnapshotDOM(snap) {
    // The SPA renders async; retry a few times until elements exist.
    let attempts = 0;
    const apply = () => {
      attempts += 1;
      restoreFormState(snap.fields);
      // restore optional-tools tab on the assisted page
      try {
        if (snap.asst && snap.asst.extra && typeof window.asstOpenExtra === "function" && window.asst && window.asst.extra !== snap.asst.extra) {
          window.asstOpenExtra(snap.asst.extra, true);
        }
      } catch (_) { /* ignore */ }
      if (snap.scrollY) window.scrollTo(0, snap.scrollY);
      if (snap.activeId) {
        const el = document.getElementById(snap.activeId);
        if (el && typeof el.focus === "function") { try { el.focus({ preventScroll: true }); } catch (_) { /* ignore */ } }
      }
      if (attempts < 20) setTimeout(apply, 250);
    };
    setTimeout(apply, 150);
  }

  function hotSwapCSS() {
    document.querySelectorAll('link[rel="stylesheet"]').forEach((link) => {
      const url = new URL(link.href, location.href);
      url.searchParams.set("dev", String(Date.now()));
      link.href = url.toString();
    });
  }

  function softReload(reason) {
    if (reloading) return;
    reloading = true;
    console.info("[forge-dev] reloading:", reason);
    snapshotState();
    // Use normal reload (not force reload) so browser keeps scroll/hash behavior.
    location.reload();
  }

  async function poll() {
    const status = await isDevStatus("/api/dev/status");
    if (!status) {
      // Server may be restarting (python change). Keep polling; when it comes back with a new boot id we'll reload.
      return;
    }
    if (!last) {
      last = status;
      return;
    }
    if (status.boot !== last.boot) {
      last = status;
      softReload("server restarted");
      return;
    }
    if (status.css !== last.css && status.js === last.js) {
      last = status;
      console.info("[forge-dev] hot-swapping CSS");
      hotSwapCSS();
      return;
    }
    if (status.js !== last.js) {
      last = status;
      softReload("frontend files changed");
    }
  }

  // Apply saved state synchronously so it is present before app.js route() runs.
  const pendingSnap = readSnapshot();
  if (pendingSnap) applySnapshotGlobals(pendingSnap);

  async function start() {
    const status = await isDevStatus("/api/dev/status");
    if (!status) return; // not in dev mode
    last = status;
    if (pendingSnap) restoreSnapshotDOM(pendingSnap);
    timer = setInterval(poll, POLL_MS);
    console.info("[forge-dev] live reload active");
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
