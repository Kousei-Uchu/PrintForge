"use strict";
/* Store catalogue suggestions (D73) and the consumables list. A suggestion only fills the form; nothing is saved until Save. */

function catalogueBox(kind, editor, apply) {
  const panel = editor.querySelector(".panel");
  if (!panel) return;
  const box = document.createElement("div");
  box.className = "banner";
  box.innerHTML = `<b>Suggest from a store</b> <input placeholder="search, e.g. pla black" size="30">
    <button type="button" class="ghost">Update store data</button> <span class="muted"></span>
    <div></div>`;
  panel.querySelector("h2").after(box);
  const [input, button, msg, list] = [box.querySelector("input"), box.querySelector("button"), box.querySelector("span"), box.querySelector("div")];
  const fail = (e) => { msg.textContent = e.message; };
  let timer, seq = 0;
  input.oninput = () => { clearTimeout(timer); timer = setTimeout(async () => {
    const mine = ++seq;
    try {
      const r = await api(`/api/catalogue/search?for=${kind}&q=${encodeURIComponent(input.value)}`);
      if (mine !== seq) return;
      msg.textContent = r.not_loaded && r.not_loaded.length ? `No data yet for: ${r.not_loaded.join(", ")}. Press Update store data.` : "";
      list.innerHTML = r.items.map((i, n) => `<div><button type="button" class="ghost" data-n="${n}">${esc(i.name)}</button> <span class="muted">${esc(i.source_label)}</span></div>`).join("");
      list.querySelectorAll("[data-n]").forEach((b) => b.onclick = () => choose(r.items[b.dataset.n]).catch(fail));
    } catch (e) { fail(e); }
  }, 250); };
  const draft = async (item, sku) => apply(await api("/api/catalogue/draft", { method: "POST", body: { for: kind, source: item.source, slug: item.slug, sku_id: sku } }));
  async function choose(item) {
    const d = await api(`/api/catalogue/item/${item.source}/${encodeURIComponent(item.slug)}`);
    if (d.variants.length < 2) return draft(item, d.variants[0] ? d.variants[0].sku_id : null);
    list.innerHTML = `<div>${esc(item.name)}: choose a variant</div>` + d.variants.map((v, n) =>
      `<button type="button" class="ghost" data-v="${n}">${esc(v.title || v.sku_id)}</button>`).join(" ");
    list.querySelectorAll("[data-v]").forEach((b) => b.onclick = () => draft(item, d.variants[b.dataset.v].sku_id).catch(fail));
  }
  button.onclick = async () => {
    try {
      await api("/api/catalogue/refresh", { method: "POST", body: {} });
      const poll = async () => {
        apiForget();
        const s = (await api("/api/catalogue/status")).refresh;
        msg.textContent = s.running ? `${s.source}: ${s.message}` : Object.values(s.errors || {}).join("; ") || "Store data updated.";
        if (s.running && box.isConnected) setTimeout(poll, 2000);
      };
      poll();
    } catch (e) { fail(e); }
  };
}

const catalogueNotes = (d) => (d.warnings || []).map((w) => `<div class="muted">${esc(w)}</div>`).join("");

const photoDraftPanel = draftPanel;
draftPanel = (d) => d.kind === "catalogue" ? `<div class="banner"><b class="bt">Filled from a store catalogue.</b> Check each value, then Save.${catalogueNotes(d)}</div>` : photoDraftPanel(d);

const plainFilamentEditor = openFilamentEditor;
openFilamentEditor = async (id, draft = null) => {
  await plainFilamentEditor(id, draft);
  if (!id) catalogueBox("filament", document.getElementById("fl-editor"), (d) => openFilamentEditor(null, d));
};

const plainPartEditor = openPartEditor;
openPartEditor = async (id) => {
  await plainPartEditor(id);
  if (id) return;
  const ed = document.getElementById("pt-editor");
  catalogueBox("part", ed, (d) => {
    const f = d.fields;
    for (const [el, k] of [["pt-name", "name"], ["pt-url", "url"], ["pt-img", "image_url"], ["pt-notes", "notes"]]) document.getElementById(el).value = f[k] || "";
    const row = ed.querySelector('[data-orow="new"]'), o = (f.options || [])[0] || {};
    for (const k of ["label", "quantity", "total_cost", "currency", "url"]) row.querySelector(`[data-of="${k}"]`).value = o[k] ?? "";
    document.getElementById("pt-msg").textContent = (d.warnings || []).join(" ");
  });
};

async function renderConsumables(view) {
  view.innerHTML = `<div class="panel"><div class="toolbar"><h2 style="margin:0">Your consumables</h2><span class="spacer"></span><button class="primary" id="cs-new">New consumable</button></div>
    <div class="help">Things you use up across many prints, such as glue, nozzles or boxes. Add them here and their cost is shared into every product's cost.</div>
    <div id="cs-list"></div></div><div id="cs-editor"></div>`;
  document.getElementById("cs-new").onclick = openConsumableEditor;
  await loadConsumables();
}

async function loadConsumables() {
  apiForget();
  const { items } = await api("/api/consumables");
  const list = document.getElementById("cs-list");
  list.innerHTML = items.length ? `<table><tr><th>Name</th><th>Category</th><th>Stock</th><th>Unit cost</th><th></th></tr>${items.map((c) => `<tr>
    <td>${c.url && /^https?:/i.test(c.url) ? `<a href="${esc(c.url)}" target="_blank" rel="noopener">${esc(c.name)}</a>` : esc(c.name)}</td>
    <td>${esc(c.category || "")}</td><td>${esc(c.stock)}</td><td>${esc(c.unit_cost ?? "?")}</td>
    <td><button class="ghost" data-id="${c.id}" data-d="-1">−1</button> <button class="ghost" data-id="${c.id}" data-d="1">+1</button>
      <button class="ghost" data-del="${c.id}">Delete</button></td></tr>`).join("")}</table>` : '<div class="muted">No consumables yet.</div>';
  list.querySelectorAll("[data-d]").forEach((b) => b.onclick = async () => {
    try { await api(`/api/consumables/${b.dataset.id}/stock`, { method: "POST", body: { delta: Number(b.dataset.d) } }); await loadConsumables(); }
    catch (e) { alert(e.message); }
  });
  list.querySelectorAll("[data-del]").forEach((b) => b.onclick = async () => { await api(`/api/consumables/${b.dataset.del}`, { method: "DELETE" }); await loadConsumables(); });
}

function openConsumableEditor() {
  const ed = document.getElementById("cs-editor");
  const fields = [["name", "Name"], ["category", "Category"], ["url", "Product link"], ["image_url", "Image link"], ["notes", "Notes"],
    ["stock", "How many you have now"], ["lifetime_print_hours", "Lifetime (print hours)"], ["quantity", "Pack quantity"], ["total_cost", "Pack price"]];
  ed.innerHTML = `<div class="panel"><h2>New consumable</h2>${fields.map(([k, l]) => `<div class="set-row"><label>${l}</label><input data-c="${k}" size="40"></div>`).join("")}
    <div class="toolbar"><button class="primary">Create consumable</button><span class="muted"></span></div></div>`;
  const get = (k) => ed.querySelector(`[data-c="${k}"]`), val = (k) => get(k).value.trim() || null;
  ed.querySelector("button.primary").onclick = async () => {
    const body = { name: val("name") || "", category: val("category"), url: val("url"), image_url: val("image_url"), notes: val("notes"),
      stock: Number(val("stock") || 0), lifetime_print_hours: val("lifetime_print_hours") ? Number(val("lifetime_print_hours")) : null };
    if (val("total_cost")) body.options = [{ quantity: Number(val("quantity") || 1), total_cost: val("total_cost"), is_selected: true }];
    try { await api("/api/consumables", { method: "POST", body }); ed.innerHTML = ""; await loadConsumables(); }
    catch (e) { ed.querySelector("span").textContent = e.message; }
  };
  catalogueBox("consumable", ed, (d) => {
    const f = d.fields, o = (f.options || [])[0] || {};
    for (const k of ["name", "category", "url", "image_url", "notes"]) get(k).value = f[k] || "";
    get("quantity").value = o.quantity ?? ""; get("total_cost").value = o.total_cost ?? "";
    ed.querySelector("span").textContent = (d.warnings || []).join(" ");
  });
}
