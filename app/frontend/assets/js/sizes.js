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
    <p data-own hidden><button data-take>Use the pose shown</button> <span class="muted">or pose the model first, untick Uncurl, then press this.</span></p><div data-frame></div><div data-out></div>`;
  const q = (s) => panel.querySelector(s), note = q("[role=status]");
  const ask = (frame, uncurl) => new Promise((resolve, reject) => {
    const asked = String(Math.random());
    const heard = (e) => { if (e.source === frame.contentWindow && e.data?.type === "size" && e.data.asked === asked) done(resolve, e.data); };
    const done = (how, value) => { clearInterval(timer); removeEventListener("message", heard); how(value); };
    addEventListener("message", heard);
    const timer = setInterval(() => {
      if (!frame.isConnected) return done(reject, new Error("stopped"));
      frame.contentWindow.postMessage({ type: "size-request", asked, uncurl }, new URL(frame.src).origin);
    }, 1500);
  });
  const open = async (asset) => {
    const { url } = await api(`/api/assisted/products/${id}/jointlab`, { method: "POST", body: { asset_id: asset } });
    q("[data-frame]").innerHTML = `<iframe allow="xr-spatial-tracking" style="width:100%;height:520px;border:0" src="${esc(url)}"></iframe>`;
    return q("iframe");
  };
  q("[data-go]").onclick = async (event) => {
    event.target.disabled = true;
    try {
      const [{ model }, rows] = await Promise.all([api(`/api/products/${id}/model`), api(`/api/variant-sources/${id}`)]);
      const prints = new Map();                      // one look at each file and plate, whichever variants share it
      (rows.length ? rows : [{ title: "Product" }]).forEach((r) => {
        const asset = r.asset_id || model?.asset?.asset_id, plate = r.asset_id ? r.plate : 0;
        if (!asset) return;
        const key = `${asset}:${plate}`;
        if (!prints.has(key)) prints.set(key, { asset, plate, titles: [] });
        prints.get(key).titles.push(r.title);
      });
      if (!prints.size) throw new Error("this product has no file");
      const measured = [];
      for (const [i, p] of [...prints.values()].entries()) {
        note.textContent = `${i + 1} of ${prints.size}: ${p.titles.join(", ")}${p.plate ? `. If JointLab asks, choose plate ${p.plate}` : ""}`;
        const frame = await open(p.asset);
        measured.push({ ...(await ask(frame, q("[data-uncurl]").checked)), titles: p.titles });
      }
      await show(sizeGroups(measured));
      q("[data-own]").hidden = prints.size !== 1;
      q("[data-take]").onclick = async () => show([{ ...(await ask(q("iframe"), q("[data-uncurl]").checked)), titles: measured[0].titles }]);
    } catch (e) { note.textContent = e.message; }
    event.target.disabled = false;
  };
  async function show(groups) {
    await api(`/api/sizes/${id}`, { method: "PUT", body: { pictures: groups.map((g) => g.png) } });
    note.textContent = groups.length === 1 ? "One size, one picture." : `${groups.length} sizes.`;
    q("[data-out]").innerHTML = groups.map((g, i) => `<p>${esc(g.titles.join(", "))}<br><a href="/api/sizes/${id}/${i + 1}" download><img src="${g.png}" alt="size picture" style="max-width:100%"></a></p>`).join("");
  }
}
