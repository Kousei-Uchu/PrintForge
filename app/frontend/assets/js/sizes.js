/* Size pictures: JointLab measures and draws each distinct print in a frame; matching sizes share one picture. */
const sameSize = (a, b) => ["length", "width", "height"].every((k) => Math.abs(a[k] - b[k]) <= Math.max(1, 0.02 * Math.max(a[k], b[k])));

function sizeGroups(measured) {
  const groups = [];
  measured.forEach((m) => {
    const found = groups.find((g) => sameSize(g, m));
    if (found) found.titles.push(...m.titles); else groups.push({ ...m, titles: [...m.titles] });
  });
  return groups;
}

async function asstSizes(box, id) {
  const panel = document.createElement("div");
  box.appendChild(panel);
  panel.innerHTML = `<h3>Size pictures</h3><p><button data-go>Make size pictures</button> <label><input type="checkbox" data-uncurl checked> Uncurl jointed models</label> <span class="muted" role="status"></span></p>
    <p class="muted">To measure a print in your own pose, press its <b>Choose pose</b> button, pose it, then press <b>Use the pose shown</b>. Forge remembers it.</p><div data-own></div><p><button data-blender hidden>Render these in Blender</button></p><div data-renders></div><div data-frame></div><div data-out></div>`;
  const q = (s) => panel.querySelector(s), note = q("[role=status]");
  const ask = (frame, uncurl, pose = null, scene = false) => new Promise((resolve, reject) => {
    const asked = String(Math.random());
    const heard = (e) => { if (e.source === frame.contentWindow && e.data?.type === "size" && e.data.asked === asked) done(resolve, e.data); };
    const done = (how, value) => { clearInterval(timer); removeEventListener("message", heard); how(value); };
    addEventListener("message", heard);
    const timer = setInterval(() => {
      if (!frame.isConnected) return done(reject, new Error("stopped"));
      frame.contentWindow.postMessage({ type: "size-request", asked, uncurl, pose, scene }, new URL(frame.src).origin);
    }, 1500);
  });
  const open = async (asset, plate) => {
    const { url } = await api(`/api/assisted/products/${id}/jointlab`, { method: "POST", body: { asset_id: asset, plate } });
    q("[data-frame]").innerHTML = `<iframe allow="xr-spatial-tracking" style="width:100%;height:520px;border:0" src="${esc(url)}"></iframe>`;
    return q("iframe");
  };
  const listPrints = async () => {
    const [{ model }, rows] = await Promise.all([api(`/api/products/${id}/model`), api(`/api/variant-sources/${id}`)]);
    const prints = new Map();                        // one look at each file and plate, whichever variants share it
    (rows.length ? rows : [{ title: "Product" }]).forEach((r) => {
      const asset = r.asset_id || model?.asset?.asset_id, plate = r.asset_id ? r.plate : 0;
      if (!asset) return;
      const key = `${asset}:${plate}`;
      if (!prints.has(key)) prints.set(key, { key, asset, plate, titles: [] });
      prints.get(key).titles.push(r.title);
    });
    if (!prints.size) throw new Error("this product has no file");
    return [...prints.values()];
  };
  const make = async () => {
    q("[data-go]").disabled = true;
    try {
      const prints = await listPrints(), saved = await api(`/api/size-poses/${id}`);
      const measured = [], stale = [];
      for (const [i, p] of prints.entries()) {
        note.textContent = `${i + 1} of ${prints.length}: ${p.titles.join(", ")}`;
        const frame = await open(p.asset, p.plate), kept = saved[p.key];
        const got = await ask(frame, kept ? kept.uncurl : q("[data-uncurl]").checked, kept?.bodies);
        if (got.stale) stale.push(p.titles.join(", "));
        measured.push({ ...got, titles: p.titles });
      }
      await show(sizeGroups(measured));
      if (stale.length) note.textContent += ` The saved pose no longer fits ${stale.join("; ")}, so choose it again.`;
      offer(prints, saved);
      const blender = q("[data-blender]");
      blender.hidden = false;
      blender.onclick = () => render(sizeGroups(measured.map((m, i) => ({ ...m, print: prints[i] }))), saved);
    } catch (e) { note.textContent = e.message; }
    q("[data-go]").disabled = false;
  };
  const render = async (groups, saved) => {
    q("[data-blender]").disabled = true;
    try {
      for (const [i, g] of groups.entries()) {
        note.textContent = `Preparing ${i + 1} of ${groups.length} for Blender…`;
        const kept = saved[g.print.key], frame = await open(g.print.asset, g.print.plate);
        const got = await ask(frame, kept ? kept.uncurl : q("[data-uncurl]").checked, kept?.bodies, true);
        if (!got.scene) throw new Error(got.error || "update JointLab to render size pictures in Blender");
        await api(`/api/size-renders/${id}`, { method: "POST", body: { ...got.scene, titles: g.titles.join(", ").slice(0, 150) } });
      }
      note.textContent = "Queued. The pictures appear below.";
      renders();
    } catch (e) { note.textContent = e.message; }
    q("[data-blender]").disabled = false;
  };
  const renders = async () => {
    const out = q("[data-renders]");
    if (!out.isConnected) return;
    const latest = new Map();                        // the list is newest first
    (await api("/api/jointlab/renders")).filter((r) => r.name?.startsWith(`size p${id}|`)).forEach((r) => latest.has(r.name) || latest.set(r.name, r));
    out.innerHTML = [...latest.values()].map((r) => `<p><b>${esc(r.name.split("|")[1])}</b> <span class="muted">${esc(r.error || (r.state === "done" ? "Blender" : r.state))}</span></p>${r.state === "done"
      ? `<a href="/api/jointlab/renders/${esc(r.id)}/image" download="size-${id}.png"><img src="/api/jointlab/renders/${esc(r.id)}/image" alt="Blender size picture" style="max-width:100%"></a>` : ""}`).join("");
    if ([...latest.values()].some((r) => r.state === "queued" || r.state === "rendering")) setTimeout(() => renders().catch(() => {}), 3000);
  };
  renders().catch(() => {});
  const offer = (prints, saved) => {
    const own = q("[data-own]");
    own.innerHTML = prints.map((p, i) => `<p>${esc(p.titles.join(", "))} <button data-choose="${i}">Choose pose</button>${saved[p.key]
      ? ` <span class="muted">own pose saved</span> <button data-forget="${i}">Forget it</button>` : ""}</p>`).join("") + `<p><button data-take hidden>Use the pose shown</button></p>`;
    const take = own.querySelector("[data-take]");
    const keep = (p, pose) => api(`/api/size-poses/${id}/${p.asset}/${p.plate}`, { method: "PUT", body: { pose } });
    const failed = (e) => { note.textContent = e.message; };
    own.querySelectorAll("[data-choose]").forEach((b) => b.onclick = async () => {
      const p = prints[b.dataset.choose];
      take.hidden = true;
      try {
        const frame = await open(p.asset, p.plate), kept = saved[p.key];
        note.textContent = `Pose ${p.titles.join(", ")}, then press Use the pose shown.`;
        take.hidden = false;
        take.onclick = async () => {
          try {
            const uncurl = q("[data-uncurl]").checked;
            const got = await ask(frame, uncurl);
            if (!got.pose) throw new Error("update JointLab to save poses");
            await keep(p, { uncurl, bodies: got.pose });
            await make();
          } catch (e) { failed(e); }
        };
        if (kept) note.textContent += " The pose shown is not the saved one; press Forget it to go back to automatic.";
      } catch (e) { failed(e); }
    });
    own.querySelectorAll("[data-forget]").forEach((b) => b.onclick = () => keep(prints[b.dataset.forget], null).then(make).catch(failed));
  };
  q("[data-go]").onclick = make;
  async function show(groups) {
    await api(`/api/sizes/${id}`, { method: "PUT", body: { pictures: groups.map((g) => g.png) } });
    note.textContent = groups.length === 1 ? "One size, one picture." : `${groups.length} sizes.`;
    q("[data-out]").innerHTML = groups.map((g, i) => `<p>${esc(g.titles.join(", "))}<br><a href="/api/sizes/${id}/${i + 1}" download><img src="${g.png}" alt="size picture" style="max-width:100%"></a></p>`).join("");
  }
}
