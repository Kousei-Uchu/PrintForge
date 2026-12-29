"use strict";
// Keeps this window up to date when another one changes something (see app/api/routes/changes.py).
// List pages redraw by themselves. Pages holding work in progress, or anything you have typed into, only offer a button.
(() => {
  const REDRAW = new Set(["dashboard", "assets", "library", "matching", "products", "filaments", "parts", "printers",
    "production", "jobs", "history", "analytics"]);
  let boot = null, rev = 0, touched = false, asking = false;

  const view = document.getElementById("view");
  view.addEventListener("input", () => { touched = true; });
  view.addEventListener("change", () => { touched = true; });
  window.addEventListener("hashchange", () => { touched = false; hide(); });

  function hide() { const b = document.getElementById("live-note"); if (b) b.remove(); }

  async function redraw() {
    const y = window.scrollY;
    hide(); touched = false; apiForget();
    await route();
    window.scrollTo(0, y);
  }

  function offer() {
    if (document.getElementById("live-note")) return;
    const b = document.createElement("button");
    b.id = "live-note"; b.className = "live-note";
    b.textContent = "Changed in another window. Reload this page";
    b.onclick = redraw;
    document.body.appendChild(b);
  }

  async function check() {
    if (asking || document.hidden) return;
    asking = true;
    try {
      const r = await (await fetch(`/api/changes?since=${rev}&window=${FORGE_WINDOW}`, { cache: "no-store" })).json();
      const first = boot !== r.boot;
      boot = r.boot; rev = r.rev;
      if (first || !r.changed) return;
      const page = (location.hash.slice(1) || "dashboard").split("/")[0];
      const busy = touched || !document.getElementById("drawer").hidden || document.getElementById("overlay")
        || view.contains(document.activeElement);
      if (REDRAW.has(page) && !busy) await redraw();
      else { apiForget(); offer(); }
    } catch (_) { /* Forge is restarting; try again next time */ } finally { asking = false; }
  }

  setInterval(check, 2000);
  document.addEventListener("visibilitychange", check);
  check();
})();
