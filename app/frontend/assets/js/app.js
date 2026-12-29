"use strict";

const SECTIONS = [
  { id: "dashboard", title: "Home", sub: "Start here. Do the steps in order and you go from nothing set up to a sliced product with a cost.", render: renderDashboard },
  { id: "agent", title: "AI helper", sub: "Ask about your products and files in plain English. It asks your permission before it changes anything.", render: renderAgent },
  { id: "products", title: "Products", sub: "Your Shopify products. Click one to see which 3D file belongs to it and what it costs.", render: renderProducts },
  { id: "assets", title: "Files", sub: "Every 3D file Forge has found on this computer. Scan your folders to add new ones.", render: renderAssets },
  { id: "scripts", title: "Scripts", sub: "For advanced users: small Python scripts that bulk-edit your library. Nothing changes until you press Apply.", render: renderScripts },
  { id: "matching", title: "Match files", sub: "Forge suggests which file belongs to which product. Check each suggestion, then confirm or reject it.", render: renderMatching },
  { id: "assisted", title: "Slice a product", sub: "Pick a product, say which objects make it up, then slice to get print time, filament and cost.", render: renderAssisted },
  { id: "jointlab", title: "Pose & render", sub: "Pose and light a print, watch the preview, then render the finished picture.", render: renderJointlab },
  { id: "slicing", title: "Slicer setup", sub: "Your slicer programs, printers and profiles. Set this up once.", render: renderSlicing },
  { id: "filaments", title: "Filaments", sub: "The filament you own. Used for colours and for working out cost.", render: renderFilaments },
  { id: "parts", title: "Parts", sub: "Extras you buy for a product (magnets, screws, boxes). Their cost is added to the product's cost.", render: renderParts },
  { id: "consumables", title: "Consumables", sub: "Things that get used up as you print (glue, nozzles, packaging).", render: renderConsumables },
  { id: "printers", title: "Printers", sub: "What each printer is doing now: status, time left, AMS filaments and camera.", render: renderPrinters },
  { id: "production", title: "Printers & costs", sub: "Your printers, and the cost of every slice. All figures are estimates from the slicer.", render: renderProduction },
  { id: "jobs", title: "Background tasks", sub: "What Forge is doing in the background, and anything waiting for your approval.", render: renderJobs },
  { id: "history", title: "History", sub: "A record of syncs, scans and changes, plus printable reports.", render: renderHistory },
  { id: "analytics", title: "Reports", sub: "How far along your catalogue is, and where the time and filament go.", render: renderAnalytics },
  { id: "settings", title: "Settings", sub: "Electricity and cost settings, and other options.", render: renderSettings },
];

function renderNav(active) { renderNavGrouped(SECTIONS, active); }

let routeToken = 0;

async function route() {
  const [id, arg] = (location.hash.slice(1) || "dashboard").split("/");       // "#assisted/12" = the Assisted page with product 12 open
  const section = SECTIONS.find((s) => s.id === id) || SECTIONS[0];
  clearTimeout(scanPoll); clearTimeout(syncPoll); clearTimeout(slicePoll); clearTimeout(agentPoll); clearTimeout(jobsPoll); clearTimeout(_printersPoll);
  renderNav(section.id);
  document.getElementById("page-title").textContent = section.title;
  document.getElementById("page-sub").textContent = section.sub || "";
  document.title = section.title + " · Forge";
  const view = document.getElementById("view");
  const token = ++routeToken;
  overlayClose(); document.getElementById("drawer").hidden = true;
  // Show placeholder lines only if the page is still loading after a moment, so quick pages do not flash.
  setTimeout(() => { if (token === routeToken && !view.firstElementChild) view.innerHTML = skeleton(); }, 150);
  view.innerHTML = "";
  if (!section.render) {
    view.innerHTML = `<div class="empty">${esc(section.title)} is planned for Phase ${section.phase}.</div>`;
    return;
  }
  try { await section.render(view, arg); } catch (e) { if (token === routeToken) view.innerHTML = `<div class="empty">${esc(e.message)}</div>`; }
}

async function loadHealth() {
  const box = document.getElementById("health-chips");
  try {
    const h = await api("/api/health");
    // each: [ready?, name, what it is for, optional?]
    const names = { orcaslicer: "OrcaSlicer", bambu_studio: "Bambu Studio" };
    const items = [
      [h.database.ok, "Database", "Where Forge keeps your data.", false, ""],
      [h.ai.reachable && h.ai.model_installed, "AI helper (Ollama)", h.ai.reachable && h.ai.model_installed ? "Ready." : "Not running. Only needed for the AI helper page and photo matching.", true, ""],
      ...Object.entries(h.slicers).map(([k, v]) => [v.found, names[k] || k, v.found ? "Found." : "Not found. You need at least one slicer to slice.", true, ""]),
      [h.blender.found, "Blender", h.blender.found ? "Found." : "Not found. Only needed for rendered pictures. Click to look for it.", true, "blender-chip"],
    ];
    const bad = items.filter((i) => !i[0] && !i[3]).length, soft = items.filter((i) => !i[0] && i[3]).length;
    const slicerOk = Object.values(h.slicers).some((v) => v.found);
    const level = bad ? "bad" : (!slicerOk ? "warn" : "ok");
    const head = bad ? "Something needs fixing" : (!slicerOk ? "No slicer found" : (soft ? "Ready (optional tools missing)" : "Everything ready"));
    const r = h.resources;
    box.innerHTML = `<details class="sys"><summary><span class="dot ${level}"></span>${esc(head)}</summary><div class="sys-body">
      ${items.map((i) => `<div class="sys-item" ${i[4] ? `id="${i[4]}" style="cursor:pointer" title="Click to look for it"` : ""}><span class="dot ${i[0] ? "ok" : (i[3] ? "warn" : "bad")}"></span><div><b>${esc(i[1])}</b><small>${esc(i[2])}${i[3] && !i[0] ? " (optional)" : ""}</small></div></div>`).join("")}
      <div class="sys-foot">Forge v${esc(h.app.version)}${r ? ` · ${r.cpu_cores} cores` : ""}<br>Press ? for keyboard shortcuts</div></div></details>`;
  } catch (e) { box.innerHTML = `<div class="chip"><span class="dot bad"></span>Can't reach Forge. Is it still running?</div>`; }
}

// What this PC has to spare and how many files are read or hashed at once (D61). Hover for the numbers.
function resourceChip(r) {
  if (!r) return "";
  const mem = r.memory_available_mb === null ? "free memory unknown" : `${(r.memory_available_mb / 1024).toFixed(1)} GB free of ${(r.memory_total_mb / 1024).toFixed(1)} GB`;
  const tip = `${r.cpu_cores} CPU cores, ${mem}. Reading ${r.library_workers} file(s) at once when analysing, hashing ${r.hash_workers} at once when scanning. Set performance.max_workers, library.analyse_workers or filesystem.hash_workers in config.yaml to change.`;
  return `<div class="chip" title="${esc(tip)}"><span class="dot ok"></span>${r.cpu_cores} cores · ${r.library_workers} workers</div>`;
}

// Click the blender chip: look for Blender (registry, usual folders), offer what is found, and only on a second yes run the slow search of C:. (D53.1)
async function findBlender() {
  const ask = async (deep) => {
    const r = await api("/api/blender/find", { method: "POST", body: { deep } });
    if (r.suggested) {
      if (confirm(`Found Blender here:\n${r.suggested}\n\nUse it?`)) {
        const c = await api("/api/blender/confirm", { method: "POST", body: { path: r.suggested } });
        alert(c.ok ? `Saved. Blender ${c.version} will be used.` : `That did not work: ${c.error || "it did not report a Blender version"}`);
        loadHealth();
      }
      return true;
    }
    return false;
  };
  try {
    if (await ask(false)) return;
    if (confirm("Blender was not found in the usual places.\n\nRun the slow search of all of C:\\ ? It can take several minutes.")) {
      if (!(await ask(true))) alert("The search did not find a blender.exe. Set blender.executable in config.yaml.");
    }
  } catch (e) { alert(e.message); }
}
document.addEventListener("click", (e) => { if (e.target.closest && e.target.closest("#blender-chip")) findBlender(); });

document.getElementById("drawer-close").addEventListener("click", () => { document.getElementById("drawer").hidden = true; });
window.addEventListener("hashchange", route);
// phones: the page list sits behind a Menu button so the page itself is the first thing you see
(() => {
  const side = document.querySelector(".sidebar"), btn = document.getElementById("nav-toggle");
  if (!side || !btn) return;
  const set = (open) => { side.classList.toggle("open", open); btn.setAttribute("aria-expanded", open ? "true" : "false"); btn.textContent = open ? "Close" : "Menu"; };
  btn.onclick = () => set(!side.classList.contains("open"));
  window.addEventListener("hashchange", () => set(false));
})();
route();
loadHealth();
