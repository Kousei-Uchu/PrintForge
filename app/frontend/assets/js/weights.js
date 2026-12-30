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
}
