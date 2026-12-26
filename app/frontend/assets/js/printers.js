"use strict";

let _printersPoll = null;

function fmtSeconds(s) {
  if (s === null || s === undefined || !isFinite(s)) return "-";
  s = Math.max(0, Math.round(Number(s)));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (h > 0) return `${h}h ${m}m`;
  return `${m}m`;
}

function printerStateTag(st) {
  const s = String(st.state || "unknown").toLowerCase();
  if (st.is_printing && s === "paused") return '<span class="tag warn">Paused</span>';
  if (st.is_printing || s === "printing" || s === "running") return '<span class="tag ok">Printing</span>';
  if (s === "idle" || s === "finish" || s === "standby") return '<span class="tag">Idle</span>';
  if (s === "error" || s === "failed") return '<span class="tag bad">Error</span>';
  if (s === "not_connected" || s === "cloud_only") return '<span class="tag muted">Not connected</span>';
  if (!st.ok && st.error) return '<span class="tag bad">Offline</span>';
  return `<span class="tag muted">${esc(st.state || "Unknown")}</span>`;
}

function renderAmsSlots(slots) {
  if (!slots || !slots.length) return `<div class="muted">No AMS/filament slot info.</div>`;
  return `<div class="ams-slots">` + slots.map(sl => {
    const col = sl.colour || "#777";
    const name = sl.material || sl.name || "Slot";
    const remain = (sl.remain !== null && sl.remain !== undefined && sl.remain !== "") ? `${esc(sl.remain)}%` : "";
    const empty = sl.empty ? " empty" : "";
    const active = sl.active ? " active" : "";
    const label = sl.ams === "ext" ? "EXT" : `A${(Number(sl.ams)||0)+1}-${(Number(sl.slot)||0)+1}`;
    return `<div class="ams-slot${empty}${active}" title="${esc(label)} ${esc(name)} ${remain}">
      <span class="ams-swatch" style="background:${esc(col)}"></span>
      <div class="ams-meta"><div class="ams-name">${esc(label)} ${esc(name)}</div><div class="muted">${remain || (sl.empty ? "Empty" : "&nbsp;")}</div></div>
    </div>`;
  }).join("") + `</div>`;
}

function renderCamera(cam, printerId) {
  if (!cam) return `<div class="muted">No camera configured.</div>`;
  const snap = cam.snapshot_url || cam.stream_url;
  if (!snap) return `<div class="muted">Camera found (${esc(cam.name || "camera")}), but no preview URL.</div>`;
  const src = snap + (snap.includes("?") ? "&" : "?") + "t=" + Date.now();
  return `<div class="printer-cam">
    <div class="muted" style="margin-bottom:6px">${esc(cam.name || "Camera")}${cam.service ? ` <span class="tag muted">${esc(cam.service)}</span>` : ""}</div>
    <img class="printer-cam-img" src="${esc(src)}" alt="Camera preview" loading="lazy" onerror="this.style.display='none';this.nextElementSibling.style.display='block'">
    <div class="muted" style="display:none">Preview unavailable. <a href="${esc(cam.stream_url || snap)}" target="_blank" rel="noopener">Open stream</a></div>
  </div>`;
}

async function renderPrinters(view) {
  clearTimeout(_printersPoll);
  view.innerHTML = `
    <div class="panel">
      <div class="toolbar">
        <div><b>Printers</b> <span class="muted" id="pm-sub">Loading status...</span></div>
        <span class="spacer"></span>
        <button id="pm-refresh" class="ghost">Refresh</button>
      </div>
      <div id="pm-grid" class="printer-grid"><div class="muted">Loading...</div></div>
    </div>`;

  const load = async () => {
    const grid = document.getElementById("pm-grid");
    const sub = document.getElementById("pm-sub");
    try {
      const data = await api("/api/printers/status");
      const items = data.items || [];
      if (sub) sub.textContent = `${items.length} printer(s)`;
      if (!items.length) {
        grid.innerHTML = `<div class="empty">No printers yet. Add one in <a href="#production">Printers &amp; costs</a>.</div>`;
        return;
      }
      grid.innerHTML = items.map(st => {
        const pct = (st.progress !== null && st.progress !== undefined) ? Math.max(0, Math.min(100, st.progress * 100)) : null;
        const remaining = st.remaining_seconds != null ? fmtSeconds(st.remaining_seconds) : "-";
        const elapsed = st.elapsed_seconds != null ? fmtSeconds(st.elapsed_seconds) : null;
        const job = st.job_name || (st.is_printing ? "(printing)" : "No active job");
        const err = (!st.ok && st.error) ? `<div class="banner bad" style="margin-top:8px">${esc(st.error)}</div>` : "";
        const msg = (st.message && st.ok && st.message !== st.raw_state) ? `<div class="muted" style="margin-top:6px">${esc(st.message)}</div>` : "";
        const temps = [];
        if (st.nozzle_temp != null) temps.push(`Nozzle ${Math.round(st.nozzle_temp)}°${st.nozzle_target ? ` / ${Math.round(st.nozzle_target)}°` : ""}`);
        if (st.bed_temp != null) temps.push(`Bed ${Math.round(st.bed_temp)}°${st.bed_target ? ` / ${Math.round(st.bed_target)}°` : ""}`);
        const cam = (st.cameras && st.cameras[0]) ? st.cameras[0] : null;
        const totalH = st.total_print_seconds != null ? `${(Number(st.total_print_seconds)/3600).toFixed(1)} h total` : null;
        return `<div class="panel printer-card">
          <div class="printer-card-head">
            <div>
              <div style="font-weight:700;font-size:16px">${esc(st.name)}</div>
              <div class="muted">${esc([st.manufacturer, st.model].filter(Boolean).join(" ") || st.connection_type || "Printer")}</div>
            </div>
            <div style="text-align:right">${printerStateTag(st)}${totalH ? `<div class="muted" style="margin-top:4px">${esc(totalH)}</div>` : ""}</div>
          </div>

          <div style="margin-top:10px">
            <div class="muted">Now printing</div>
            <div style="font-weight:600; margin:2px 0 6px">${esc(job)}</div>
            <div class="progress" style="height:10px"><i style="width:${pct != null ? pct.toFixed(1) : 0}%"></i></div>
            <div class="printer-stats">
              <span>${pct != null ? pct.toFixed(1) + "%" : "-"}</span>
              <span>Remaining: <b>${remaining}</b></span>
              ${elapsed ? `<span>Elapsed: ${elapsed}</span>` : ""}
            </div>
          </div>

          ${temps.length ? `<div class="muted" style="margin-top:8px">${esc(temps.join(" · "))}</div>` : ""}
          ${err}${msg}

          <div style="margin-top:12px">
            <div style="font-weight:600;margin-bottom:6px">Filaments / AMS</div>
            ${renderAmsSlots(st.ams_slots)}
          </div>

          <div style="margin-top:12px">
            <div style="font-weight:600;margin-bottom:6px">Camera</div>
            ${renderCamera(cam, st.id)}
          </div>
        </div>`;
      }).join("");
    } catch (e) {
      grid.innerHTML = `<div class="banner bad">${esc(e.message)}</div>`;
    }
  };

  document.getElementById("pm-refresh").onclick = load;
  await load();
  const tick = async () => {
    if (location.hash.slice(1).split("/")[0] !== "printers") return;
    await load().catch(() => {});
    _printersPoll = setTimeout(tick, 15000);
  };
  clearTimeout(_printersPoll);
  _printersPoll = setTimeout(tick, 15000);
}
