/* Shopify weight, shown on the guided flow's last step. */
async function asstWeights(box, id) {
  const panel = document.createElement("div");
  box.appendChild(panel);
  const show = async (message = "") => {
    let d;
    try { d = await api(`/api/weights/${id}`); } catch (e) { panel.innerHTML = `<h3>Shopify weight</h3><p class="muted">${esc(e.message)}</p>`; return; }
    const parts = [...new Map(d.parts.map((p) => [p.id, p])).values()];
    panel.innerHTML = `<h3>Shopify weight</h3>
      ${parts.map((p) => `<p><label>${esc(p.name)}, grams each <input type="number" min="0" step="0.1" data-part="${p.id}" value="${p.grams ?? ""}"></label></p>`).join("")}
      <table>${d.variants.map((v) => `<tr><td>${esc(v.title)}</td><td>${v.total_g === null ? "unknown" : `${v.total_g} g (${v.printed_g} printed + ${v.parts_g} parts)`}</td></tr>`).join("")}</table>
      <p><button data-write ${d.missing.length ? "disabled" : ""}>Write these weights to Shopify</button> <span class="muted">${esc(message)}</span></p>`;
    panel.querySelectorAll("[data-part]").forEach((i) => i.onchange = () => api("/api/weights/parts", { method: "PUT", body: { grams: { [i.dataset.part]: +i.value } } }).then(() => show()).catch((e) => show(e.message)));
    panel.querySelector("[data-write]").onclick = () => api(`/api/weights/${id}/write`, { method: "POST" }).then((r) => show(`Written to ${r.written} variant(s).`)).catch((e) => show(e.message));
  };
  await show();
  await asstVariantFiles(panel, id, show);
}

/* Variants that are a different print: their own file, or one plate of a shared one. */
async function asstVariantFiles(after, id, refresh) {
  const box = document.createElement("details");
  after.after(box);
  let found = [];
  const { model } = await api(`/api/products/${id}/model`);
  const draw = async (message = "") => {
    const rows = await api(`/api/variant-sources/${id}`);
    const files = new Map(found.map((a) => [a.id, a.filename]));
    if (model?.asset) files.set(model.asset.asset_id, model.asset.filename + " (product's file)");
    rows.forEach((r) => r.asset_id && !files.has(r.asset_id) && files.set(r.asset_id, r.filename));
    box.innerHTML = `<summary>Variants with a different print (size, design, keyring…)</summary>
      <p><input type="search" data-q placeholder="Search files, then pick one below"> <button data-find>Search</button> <span class="muted">${esc(message)}</span></p>
      ${rows.map((r) => `<p data-v="${r.id}">${esc(r.title)} <select><option value="">Same print as the product</option>
        ${[...files].map(([a, n]) => `<option value="${a}" ${a === r.asset_id ? "selected" : ""}>${esc(n)}</option>`).join("")}</select>
        plate <input type="number" min="0" value="${r.plate}" style="width:5em" title="0 = the whole file">
        ${r.asset_id ? (r.sliced ? "sliced" : "<button data-slice>Slice it</button>") : ""}</p>`).join("")}`;
    box.querySelector("[data-find]").onclick = async () => {
      const r = await api(`/api/assets?page_size=25&availability=available&q=${encodeURIComponent(box.querySelector("[data-q]").value)}`);
      found = r.items.filter((a) => /3mf/i.test(a.filename));
      draw(`${found.length} file(s) found`);
    };
    box.querySelectorAll("[data-v]").forEach((row) => {
      const save = () => api(`/api/variant-sources/${row.dataset.v}`, { method: "PUT", body: { asset_id: +row.querySelector("select").value || null, plate: +row.querySelector("input").value || 0 } })
        .then(() => draw()).then(() => refresh()).catch((e) => draw(e.message));
      row.querySelector("select").onchange = row.querySelector("input").onchange = save;
      const slice = row.querySelector("[data-slice]");
      if (slice) slice.onclick = () => api(`/api/variant-sources/${row.dataset.v}/slice`, { method: "POST" })
        .then(() => draw("Slicing. Come back here when Background tasks shows it finished.")).catch((e) => draw(e.message));
    });
  };
  await draw();
}
