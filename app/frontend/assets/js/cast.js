"use strict";
/* "#jointlab/cast": this PC's screen, for reading the slicer and renders from the headset. View only. */

async function renderCast(view) {
  view.innerHTML = `<p><a href="#jointlab">Back to Pose &amp; render</a></p>
    <p><button id="cast-usb">Connect Quest over USB</button> <button id="cast-live">Start live video (OBS)</button> <button id="cast-end">Stop it</button> <label>Screen <select id="cast-screen"></select></label>
      <button id="cast-full">Full screen</button> <button id="cast-apps">Install programs</button> <span id="cast-note" class="muted" role="status"></span></p>
    <img id="cast-img" alt="This PC's screen" style="display:block;width:100%;background:#000">
    <video id="cast-video" autoplay muted playsinline hidden style="display:block;width:100%;background:#000"></video>`;
  const q = (s) => view.querySelector(s), img = q("#cast-img"), note = q("#cast-note"), pick = q("#cast-screen");
  q("#cast-apps").onclick = () => showRequiredApps(true).catch((e) => { note.textContent = e.message; });

  q("#cast-usb").onclick = async () => {
    try {
      const { url } = await api("/api/cast/connect", { method: "POST" });
      note.textContent = `Connected. In the Quest browser, open ${url}`;
    } catch (e) { note.textContent = e.message; }
  };

  const video = q("#cast-video");
  let peer = null;
  const stills = () => { if (peer) peer.close(); peer = null; video.hidden = true; video.srcObject = null;
    if (img.hidden) { img.hidden = false; next(); } };     // only restart the still pictures if they had stopped
  // Ask for the WebRTC picture. OBS takes a moment to start sending, so a refusal is tried again.
  const watch = async () => {
    const pc = peer = new RTCPeerConnection();
    pc.addTransceiver("video", { direction: "recvonly" });
    pc.ontrack = (e) => { video.srcObject = new MediaStream([e.track]); video.hidden = false; img.hidden = true; };
    pc.onconnectionstatechange = () => { if (pc === peer && pc.connectionState === "failed") { note.textContent = "Lost the live video, showing still pictures."; stills(); } };
    await pc.setLocalDescription(await pc.createOffer());
    await new Promise((done) => { if (pc.iceGatheringState === "complete") done(); pc.onicegatheringstatechange = () => pc.iceGatheringState === "complete" && done(); setTimeout(done, 2000); });
    for (let tries = 0; pc === peer && img.isConnected; tries++) {
      const r = await fetch("/api/cast/live/whep", { method: "POST", headers: { "Content-Type": "application/sdp" }, body: pc.localDescription.sdp });
      if (r.ok) { await pc.setRemoteDescription({ type: "answer", sdp: await r.text() }); note.textContent = "Live video."; return; }
      if (tries >= 15) { note.textContent = "No live video arrived from OBS."; stills(); return; }
      await new Promise((again) => setTimeout(again, 1000));
    }
    pc.close();
  };
  q("#cast-live").onclick = async () => {
    note.textContent = "Starting OBS…";
    try { await api("/api/cast/live/start", { method: "POST" }); if (peer) peer.close(); await watch(); }
    catch (e) { note.textContent = e.message; }
  };
  q("#cast-end").onclick = async () => {
    try { await api("/api/cast/live/stop", { method: "POST" }); note.textContent = ""; stills(); }
    catch (e) { note.textContent = e.message; }
  };
  q("#cast-full").onclick = () => (video.hidden ? img : video).requestFullscreen();
  // a headset opening this page while the video is already running joins it
  fetch("/api/cast/live/status").then((r) => r.json()).then((s) => { if (s.live && img.isConnected) watch(); }).catch(() => {});

  const screens = await api("/api/cast/screens");
  pick.innerHTML = `<option value="0">Follow the slicer</option>` + screens.map((s) => `<option value="${s.screen}">${s.screen} (${s.width} × ${s.height})</option>`).join("");

  // One frame is asked for only after the last has arrived, so a slow link lowers the frame rate and never queues up.
  const next = () => {
    if (!img.isConnected) { if (peer) peer.close(); return; }      // the person moved to another page
    if (img.hidden) return;                                        // the live video is showing
    if (document.hidden) { setTimeout(next, 500); return; }        // a minimised window costs nothing
    img.src = `/api/cast/frame.jpg?screen=${pick.value}&t=${Date.now()}`;
  };
  img.onload = () => setTimeout(next, 60);
  img.onerror = () => { note.textContent = "Lost the picture. Trying again…"; setTimeout(next, 1000); };
  next();
}
