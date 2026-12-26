"""Turn a chosen catalogue item and variant into a DRAFT for the normal Filament / Part / Consumable form (DECISIONS D73).

Same shape as the spool-scan draft: `fields` (what to put in the form), `sources` (where each value came from), `origins` (claimed / estimated
for the properties that carry one) and `warnings`. Nothing is saved. A value the store does not state is left out, never guessed; the two
exceptions are marked as such in `sources`: the finish (from the product line's name, 'estimated') and the typical density for the material.
"""
from __future__ import annotations

import time
from typing import Any

from app.core.config import AppConfig
from app.services.catalogue.colour import ColourResolver
from app.services.catalogue.fetch import CatalogueError
from app.services.catalogue.parse import pack_quantity
from app.services.catalogue.store import CatalogueStore
from app.services.catalogue.types import Filament, Product, TypedCatalogue, Variant
from app.services.filaments import material as mat

# product-line word -> Forge finish. Only the confident ones; everything else is left for the owner.
FINISH_FROM_SUBTYPE = {"matte": "matte", "silk": "silk", "silk+": "silk", "metal": "metallic", "translucent": "translucent"}


def _money(v: float | None) -> str | None:
    return None if v is None else f"{v:.2f}"


def compose_name(vendor: str | None, name: str, colour: str | None = None) -> str:
    parts: list[str] = []
    if vendor and not name.lower().startswith(vendor.lower()):
        parts.append(vendor)
    parts.append(name)
    if colour and colour.lower() not in name.lower():
        parts.append(colour)
    return " ".join(parts)[:200]


def pick_variant(p: Product, sku_id: str | None) -> Variant | None:
    if sku_id:
        for v in p.variants:
            if v.sku_id == sku_id:
                return v
        raise CatalogueError("that variant is not in the catalogue copy (it may have been refreshed since); search again")
    if len(p.variants) == 1:
        return p.variants[0]
    if not p.variants:
        return None
    raise CatalogueError("this product has several variants: choose one")


def _stamp(cat: TypedCatalogue, p: Product, v: Variant | None, store: CatalogueStore) -> tuple[str, dict[str, Any]]:
    loaded = store.load(cat.source)
    when = time.strftime("%Y-%m-%d", time.localtime(loaded[1])) if loaded else cat.generated_at[:10]
    return when, {"source": cat.source, "label": cat.label, "slug": p.slug, "sku_id": v.sku_id if v else None, "url": p.url, "fetched": when}


def filament_draft(store: CatalogueStore, resolver: ColourResolver, source: str, slug: str, sku_id: str | None) -> dict[str, Any]:
    p, cat = store.find(source, slug)
    if not isinstance(p, Filament):
        raise CatalogueError("that catalogue item is not a filament")
    v = pick_variant(p, sku_id)
    sc = store.source(source)
    when, ref = _stamp(cat, p, v, store)
    fields: dict[str, Any] = {}
    sources: dict[str, dict[str, Any]] = {}
    origins: dict[str, str] = {}
    warnings: list[str] = []
    cat_src = {"from": "catalogue", "store": cat.label, "url": p.url}

    def put(k: str, val: Any, src: dict[str, Any] | None = None, origin: str | None = None) -> None:
        if val in (None, "", []):
            return
        fields[k] = val
        sources[k] = src or cat_src
        if origin:
            origins[k] = origin

    colour = v.colour if v else None
    put("name", compose_name(p.vendor, p.name, colour.name if colour else None))
    put("manufacturer", p.vendor)
    put("brand", p.name)
    put("material_type", p.material)
    put("material_variant", p.subtype)
    put("colour_name", colour.name if colour else None)
    put("diameter_mm", p.diameter_mm, cat_src if sc.default_diameter_mm is None or p.diameter_mm != sc.default_diameter_mm
        else {**cat_src, "note": f"{cat.label} only sells this diameter"})
    put("spool_weight_g", v.weight_g if v else None)
    put("spool_price", _money(v.price) if v else None)
    put("url", p.url)
    fields["currency"] = cat.currency
    sources["currency"] = {**cat_src, "note": "assumed from the source's setting: the store's feed does not state its currency"} if sc.kind == "shopify" else cat_src
    if v and v.compare_at_price and v.price and v.price < v.compare_at_price:
        warnings.append(f"on sale: the price is {_money(v.price)}, usually {_money(v.compare_at_price)}")
    if v and v.in_stock is False:
        warnings.append("this variant is listed as sold out")
    if v and v.with_spool is False:
        warnings.append("this is a refill (no spool); the weight is the filament only")
    if v and v.weight_g is None:
        warnings.append("the store does not state a spool weight for this variant, so none was filled in")

    fin = FINISH_FROM_SUBTYPE.get((p.subtype or "").lower())
    if fin:
        put("finish", fin, {"from": "derived", "note": f"from the product line '{p.subtype}'"}, "estimated")
    dens = mat.typical_density((p.material or "").rstrip("+"))
    if dens:
        put("density_g_cm3", dens, {"from": "typical", "note": "typical value for the material, not from the store"}, "estimated")

    if v and colour is not None and colour.hex:
        put("colour_hex", colour.hex, {"from": "catalogue", "store": cat.label, "url": p.url, "note": "the hex code the store publishes"}, "claimed")
    elif v and colour is not None:
        res = ColourResolver.resolve(resolver, sc.colour_from, colour.swatch_url, v.image_url)
        warnings.extend(res["warnings"])
        if res["hex"]:
            label = "the colour's swatch picture" if res["method"] == "swatch" else "the hex code printed in the variant's picture"
            put("colour_hex", res["hex"], {"from": res["method"], "store": cat.label, "url": res["url"], "note": f"from {label}"}, "claimed")
    elif v is not None:
        warnings.append("this variant has no colour option, so no colour was filled in")

    put("notes", f"Suggested from {cat.label} on {when}" + (f"; SKU {v.sku_code or v.sku_id}" if v and (v.sku_code or v.sku_id) else "") + ".")
    sources["notes"] = {"from": "derived", "note": "a note of where this came from"}
    return {"kind": "catalogue", "for": "filament", "fields": fields, "sources": sources, "origins": origins, "warnings": warnings, "catalogue": ref}


def part_like_draft(store: CatalogueStore, cfg: AppConfig, kind: str, source: str, slug: str, sku_id: str | None) -> dict[str, Any]:
    """A draft for the New part or New consumable form: name, link, image, notes and ONE purchase option (the variant picked)."""
    p, cat = store.find(source, slug)
    v = pick_variant(p, sku_id)
    when, ref = _stamp(cat, p, v, store)
    warnings: list[str] = []
    cat_src = {"from": "catalogue", "store": cat.label, "url": p.url}
    fields: dict[str, Any] = {"name": compose_name(p.vendor, p.name, None), "url": p.url, "image_url": (v.image_url if v and v.image_url else p.image_url)}
    sources: dict[str, dict[str, Any]] = {k: cat_src for k in ("name", "url", "image_url") if fields.get(k)}
    label = (v.title if v and v.title else None)
    bits: list[str] = []
    ctype = getattr(p, "consumable_type", None) or getattr(p, "part_type", None)
    if kind == "consumable" and ctype:
        fields["category"] = ctype
        sources["category"] = {"from": "derived", "note": "worked out from the product name"}
    elif ctype:
        bits.append(f"Type: {ctype}.")
    models = getattr(p, "compatible_models", None) or []
    if models:
        bits.append(f"Mentions: {', '.join(models)}.")
    bits.append(f"Suggested from {cat.label} on {when}" + (f"; SKU {v.sku_code or v.sku_id}" if v and (v.sku_code or v.sku_id) else "") + ".")
    fields["notes"] = " ".join(bits)
    sources["notes"] = {"from": "derived", "note": "a note of where this came from"}
    if v is not None and v.price is not None:
        texts = [label or "", *v.options.values(), p.name]
        qty = pack_quantity(texts)
        if qty is None:
            qty = 1
            warnings.append("the pack size is not stated, so the purchase option is entered as 1 unit: change the quantity if it is a pack")
        fields["options"] = [{"label": (label or "")[:200] or None, "quantity": qty, "total_cost": _money(v.price), "currency": cat.currency, "url": p.url,
                              "is_selected": True}]
        sources["options"] = {**cat_src, "note": "price and pack size of the variant you picked"}
        if v.compare_at_price and v.price < v.compare_at_price:
            warnings.append(f"on sale: the price is {_money(v.price)}, usually {_money(v.compare_at_price)}")
    elif v is not None:
        warnings.append("the store lists no price for this variant, so no purchase option was drafted")
    if v and v.in_stock is False:
        warnings.append("this variant is listed as sold out")
    if cat.currency.upper() != cfg.production.currency.upper():
        warnings.append(f"priced in {cat.currency}, but costs are worked out in {cfg.production.currency}; Forge does not convert, so the cost will show as unknown until the option is entered in {cfg.production.currency}")
    return {"kind": "catalogue", "for": kind, "fields": fields, "sources": sources, "origins": {}, "warnings": warnings, "catalogue": ref}
