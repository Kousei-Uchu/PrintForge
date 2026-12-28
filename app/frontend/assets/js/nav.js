"use strict";
/* Navigation (D61): the sidebar in four groups, a quick switcher (Ctrl+K, or g), page shortcuts (g then a letter), "/" to search, j and k to move
   through rows, and "?" for the list. Page addresses (#assets and the rest) are unchanged, so old bookmarks keep working. */

const NAV_GROUPS = [
  { name: "Start", ids: ["dashboard", "agent"] },
  { name: "Your library", ids: ["products", "assets", "matching", "scripts"] },
  { name: "Make & slice", ids: ["assisted", "jointlab", "slicing", "filaments", "parts", "consumables", "production"] },
  { name: "Check & adjust", ids: ["jobs", "history", "analytics", "settings"] },
];
// g then this letter; each letter is used once
const NAV_KEYS = { dashboard: "d", agent: "a", assets: "s", products: "p", matching: "m", scripts: "c", assisted: "i", jointlab: "o", slicing: "l",
                   filaments: "f", parts: "t", consumables: "b", production: "r", jobs: "j", history: "h", analytics: "n", settings: "e" };

function renderNavGrouped(sections, active) {
  const byId = Object.fromEntries(sections.map((s) => [s.id, s]));
  const collapsed = navCollapsed();
  document.getElementById("nav").innerHTML = NAV_GROUPS.map((g) => {
    const open = !collapsed.has(g.name) || g.ids.includes(active);
    return `<div class="nav-group"><button class="nav-head" data-group="${esc(g.name)}" aria-expanded="${open}">${esc(g.name)}<span class="nav-caret">${open ? "▾" : "▸"}</span></button>
      <div class="nav-items" ${open ? "" : "hidden"}>${g.ids.filter((id) => byId[id]).map((id) => {
        const s = byId[id];
        return `<a href="#${s.id}" class="${s.id === active ? "active" : ""} ${s.render ? "" : "soon"}" ${s.id === active ? 'aria-current="page"' : ""}>${esc(s.title)}<kbd>${NAV_KEYS[id] || ""}</kbd></a>`;
      }).join("")}</div></div>`;
  }).join("");
}

function navCollapsed() {
  try { return new Set(JSON.parse(localStorage.getItem("forge.nav.collapsed") || "[]")); } catch (_) { return new Set(); }
}
function navSaveCollapsed(set) { try { localStorage.setItem("forge.nav.collapsed", JSON.stringify([...set])); } catch (_) { /* private mode */ } }

document.addEventListener("click", (e) => {
  const head = e.target.closest && e.target.closest(".nav-head");
  if (!head) return;
  const set = navCollapsed(), name = head.dataset.group;
  if (set.has(name)) set.delete(name); else set.add(name);
  navSaveCollapsed(set);
  const items = head.nextElementSibling, open = !set.has(name);
  items.hidden = !open; head.setAttribute("aria-expanded", String(open)); head.querySelector(".nav-caret").textContent = open ? "▾" : "▸";
});

// ---- overlays: quick switcher and shortcut list
function overlayClose() { const o = document.getElementById("overlay"); if (o) o.remove(); }

function openSwitcher() {
  overlayClose();
  const items = NAV_GROUPS.flatMap((g) => g.ids.map((id) => ({ id, group: g.name, title: SECTIONS.find((s) => s.id === id).title })));
  const o = document.createElement("div");
  o.id = "overlay"; o.className = "overlay";
  o.innerHTML = `<div class="palette" role="dialog" aria-label="Go to page"><input id="pal-q" placeholder="Go to page... (type, then Enter)" autocomplete="off"><div id="pal-list"></div></div>`;
  document.body.appendChild(o);
  let sel = 0, shown = items;
  const draw = () => {
    document.getElementById("pal-list").innerHTML = shown.map((it, i) =>
      `<div class="pal-row ${i === sel ? "sel" : ""}" data-id="${it.id}"><span>${esc(it.title)}</span><span class="muted">${esc(it.group)} <kbd>g ${NAV_KEYS[it.id] || ""}</kbd></span></div>`).join("") || '<div class="muted" style="padding:8px">No page matches.</div>';
  };
  const go = (id) => { overlayClose(); location.hash = "#" + id; };
  const q = document.getElementById("pal-q");
  q.focus(); draw();
  q.addEventListener("input", () => { const t = q.value.trim().toLowerCase(); shown = items.filter((it) => it.title.toLowerCase().includes(t) || it.group.toLowerCase().includes(t)); sel = 0; draw(); });
  q.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown") { e.preventDefault(); sel = Math.min(shown.length - 1, sel + 1); draw(); }
    else if (e.key === "ArrowUp") { e.preventDefault(); sel = Math.max(0, sel - 1); draw(); }
    else if (e.key === "Enter" && shown[sel]) { e.preventDefault(); go(shown[sel].id); }
  });
  document.getElementById("pal-list").addEventListener("click", (e) => { const r = e.target.closest(".pal-row"); if (r) go(r.dataset.id); });
  o.addEventListener("mousedown", (e) => { if (e.target === o) overlayClose(); });
}

function openShortcutHelp() {
  overlayClose();
  const o = document.createElement("div");
  o.id = "overlay"; o.className = "overlay";
  const row = (k, d) => `<div class="pal-row"><span>${d}</span><span><kbd>${k}</kbd></span></div>`;
  o.innerHTML = `<div class="palette" role="dialog" aria-label="Keyboard shortcuts"><div style="padding:8px 10px"><b>Keyboard shortcuts</b></div>
    ${row("Ctrl K", "Go to any page")}${row("g then a letter", "Jump to a page (letters are shown in the sidebar)")}${row("/", "Search on this page")}
    ${row("j / k", "Next / previous row in a list")}${row("Enter", "Open the row you are on")}${row("Esc", "Close this, the drawer or a pop-up")}${row("?", "Show this list")}</div>`;
  document.body.appendChild(o);
  o.addEventListener("mousedown", () => overlayClose());
}

function typingInField(e) {
  const t = e.target;
  return t && (t.isContentEditable || /^(input|textarea|select)$/i.test(t.tagName));
}

let _gPending = 0;
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") { overlayClose(); const d = document.getElementById("drawer"); if (d && !d.hidden) d.hidden = true; return; }
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); openSwitcher(); return; }
  if (e.key === "Enter" && !e.defaultPrevented && e.target.matches && e.target.matches("tr.row[tabindex], .cand[tabindex]")) { e.preventDefault(); e.target.click(); return; }   // a page that handles Enter itself calls preventDefault first
  if (e.ctrlKey || e.metaKey || e.altKey || typingInField(e) || document.getElementById("overlay")) return;
  if (_gPending && Date.now() - _gPending < 1200) {
    _gPending = 0;
    const id = Object.keys(NAV_KEYS).find((k) => NAV_KEYS[k] === e.key.toLowerCase());
    if (id) { e.preventDefault(); location.hash = "#" + id; }
    return;
  }
  if (e.key === "g") { _gPending = Date.now(); return; }
  if (e.key === "?") { e.preventDefault(); openShortcutHelp(); return; }
  if (e.key === "/") {
    const f = document.querySelector("#view input[type=search], #view input[id$='-q'], #view input[placeholder*='earch']");
    if (f) { e.preventDefault(); f.focus(); f.select(); }
    return;
  }
  if (e.key === "j" || e.key === "k") {
    const rows = [...document.querySelectorAll("#view tr.row[tabindex], #view .cand[tabindex]")];
    if (!rows.length) return;
    const i = rows.indexOf(document.activeElement);
    const next = e.key === "j" ? Math.min(rows.length - 1, i + 1) : Math.max(0, i < 0 ? 0 : i - 1);
    e.preventDefault(); rows[next].focus(); rows[next].scrollIntoView({ block: "nearest" });
  }
});
