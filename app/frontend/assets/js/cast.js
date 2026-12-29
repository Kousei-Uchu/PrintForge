"use strict";
/* "#jointlab/cast": this PC's screen, for reading the slicer and renders from the headset. View only. */

async function renderCast(view) {
  view.innerHTML = `<p><a href="#jointlab">Back to Pose &amp; render</a></p>
    <p><button id="cast-usb">Connect Quest over USB</button> <label>Screen <select id="cast-screen"></select></label>
      <button id="cast-full">Full screen</button> <span id="cast-note" class="muted" role="status"></span></p>
    <img id="cast-img" alt="This PC's screen" style="display:block;width:100%;background:#000">`;
  const q = (s) => view.querySelector(s), img = q("#cast-img"), note = q("#cast-note"), pick = q("#cast-screen");

  q("#cast-usb").onclick = async () => {
    try {
      const { url } = await api("/api/cast/connect", { method: "POST" });
      note.textContent = `Connected. In the Quest browser, open ${url}`;
    } catch (e) { note.textContent = e.message; }
  };
  q("#cast-full").onclick = () => img.requestFullscreen();

  const screens = await api("/api/cast/screens");
  pick.innerHTML = `<option value="0">Follow the slicer</option>` + screens.map((s) => `<option value="${s.screen}">${s.screen} (${s.width} × ${s.height})</option>`).join("");

  // One frame is asked for only after the last has arrived, so a slow link lowers the frame rate and never queues up.
  const next = () => {
    if (!img.isConnected) return;                                  // the person moved to another page
    if (document.hidden) { setTimeout(next, 500); return; }        // a minimised window costs nothing
    img.src = `/api/cast/frame.jpg?screen=${pick.value}&t=${Date.now()}`;
  };
  img.onload = () => setTimeout(next, 60);
  img.onerror = () => { note.textContent = "Lost the picture. Trying again…"; setTimeout(next, 1000); };
  next();
}
