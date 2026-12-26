"""Turning a store's raw product data into typed records. Pure functions: no network, no files, so they are tested on saved JSON.

Two raw formats are understood:
* Bambu Lab's store API (`queryById` product detail): SKUs in `productSkuList`, options in `productSkuPropertyList`, an `isFilament` flag.
* Shopify `products.json`: `variants[]`, `options[]`, `tags`, `product_type`.
Kind (filament / part / consumable / other) is a name-and-tag heuristic and can be wrong; the owner reviews every suggestion.
"""
from __future__ import annotations

import re
import time
from typing import Any, Iterable

from app.services.catalogue.types import (Colour, Consumable, Filament, Part, Product, ProductKind, TypedCatalogue, Variant)

# ---------------------------------------------------------------------------------------------------------------- small helpers


def to_float(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        m = re.search(r"-?\d+(?:\.\d+)?", v.replace(",", ""))
        if m:
            return float(m.group(0))
    return None


def uniq(items: Iterable[str]) -> list[str]:
    seen: dict[str, None] = {}
    for i in items:
        i = (i or "").strip()
        if i:
            seen.setdefault(i, None)
    return list(seen)


def strip_html(html: Any, limit: int = 2000) -> str | None:
    if not isinstance(html, str):
        return None
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = text.replace("&nbsp;", " ").replace("&amp;", "&")
    return re.sub(r"\s+", " ", text).strip()[:limit] or None


def parse_colour(value: str, swatch: str | None = None) -> Colour:
    """'Jade White (10100)' -> Colour('Jade White', '10100')."""
    m = re.match(r"^(.*?)\s*\(([A-Za-z0-9\-]+)\)\s*$", value.strip())
    if m and m.group(1):
        return Colour(name=m.group(1).strip(), code=m.group(2), swatch_url=swatch)
    return Colour(name=value.strip(), swatch_url=swatch)


def shared_value(values: Iterable[Any]) -> Any:
    s = {v for v in values if v is not None}
    return s.pop() if len(s) == 1 else None


def price_range(variants: list[Variant]) -> tuple[float | None, float | None, bool | None]:
    prices = [v.price for v in variants if v.price is not None]
    stocks = [v.in_stock for v in variants if v.in_stock is not None]
    return (min(prices) if prices else None, max(prices) if prices else None, any(stocks) if stocks else None)


# ---------------------------------------------------------------------------------------------------------------- recognisers

MATERIAL_RE = re.compile(
    r"(?<![A-Za-z0-9])(PLA\+|PLA|PCTG|PETG|PET-CF|PET|ABS|ASA|TPU|PC|PAHT-CF|PAHT|PA6-CF|PA6-GF|PA6|PA12|PA|PPA-CF|PPA|PPS-CF|PPS|PVA|HIPS)(?![A-Za-z0-9])",
    re.I)
SUBTYPE_WORDS = ["Basic", "Matte", "Silk+", "Silk", "Galaxy", "Sparkle", "Marble", "Metal", "Glow", "Translucent", "Tough+", "Tough", "Aero",
                 "Lite", "Wood", "Gradient", "Dual Color", "Tri-Color", "CF", "GF", "HF", "FR", "Support", "Impact", "Carbon Fiber",
                 "Glass Fiber", "High Speed", "95A", "90A", "85A"]
FILAMENT_HINT_RE = re.compile(r"\bfilament\b", re.I)
NON_FILAMENT_RE = re.compile(r"\b(printer|nozzle|hotend|build ?plate|dryer|cutter|toolhead|extruder|spool holder|filament buffer|laser|cyberbrick|"
                             r"enclosure|sheet|board|cable|tube|fan|belt|gear|combo|bundle)\b", re.I)
# Things that wear out or get used up. Checked before PART_TYPES.
CONSUMABLE_TYPES: list[tuple[str, str]] = [
    ("nozzle", r"\bnozzle"),
    ("build plate", r"\bbuild ?plate|\bpei\b|\bprint(?:ing)? sheet|\b(?:cool|engineering|high[- ]temp|textured|smooth|gold|supertack)\b[^,]{0,25}\bplate\b"),
    ("PTFE tube", r"\b(?:ptfe|pvc|silicone)[ -]tubes?\b(?!\s+(?:bracket|holder|mount|connector|fitting))"),
    ("adhesive", r"\bglue|\badhesive (?:spray|sheet|tape)"),
    ("lubricant", r"\blubric|\bgrease|\boil\b"),
    ("cleaning", r"\bcleaning|\bisopropyl|\bbrush"),
    ("filter", r"\bfilter"),
    ("blade", r"\bblade"),
    ("silicone sock", r"\bsilicone sock|\bsocks?\b"),
    ("tape", r"\btape"),
    ("desiccant", r"\bdesiccant|\bsilica"),
]
PART_TYPES: list[tuple[str, str]] = [
    ("hotend", r"\bhot ?end|\bheat ?break|\bheater"),
    ("extruder", r"\bextruder|\btoolhead"),
    ("heatbed", r"\bheat ?bed|\bbed\b"),
    ("belt", r"\bbelt"),
    ("fan", r"\bfan\b"),
    ("gear", r"\bgear|\bsprocket"),
    ("cable", r"\bcable|\bribbon|\bharness"),
    ("rod / bearing", r"\brod\b|\bbearing|\bslider|\bscrew|\bbolt|\bpulley|\bmagnet"),
    ("cutter", r"\bcutter|\bknife"),
    ("wiper / purge", r"\bwiper|\bpurge|\bwaste"),
    ("board / electronics", r"\bmotor|\bsensor|\bcamera|\bmodule|\bpcb|\bboard\b"),
    ("AMS part", r"\bams\b|\bfilament buffer|\bspool holder"),
    ("spool", r"\bempty spool|\bspool\b"),
    ("assembly / structural", r"\bassembl|\bpanel\b|\bbracket|\blever\b|\bcover\b|\bstrut"),
]
MODEL_RE = re.compile(r"(?<![A-Za-z0-9])(X1 ?Carbon|X1C|X1E|X1|P1P|P1S|P1|P2S|P3C|A1 ?mini|A1|A2L|H2D|H2S|H2C|H3C|R1|E1|"
                      r"AMS ?Lite|AMS ?2 ?Pro|AMS ?HT|AMS)(?![A-Za-z0-9])", re.I)


def _match(table: list[tuple[str, str]], text: str) -> str | None:
    for label, rx in table:
        if re.search(rx, text, re.I):
            return label
    return None


def detect_models(text: str) -> list[str]:
    return uniq(re.sub(r"\s+", " ", m.group(1)).upper().replace("MINI", "mini") for m in MODEL_RE.finditer(text))


def classify(name: str, categories: list[str], product_type: str | None, is_filament_flag: bool | None = None) -> ProductKind:
    """`is_filament_flag` is the store's own flag when it has one (Bambu): True/False is trusted (a few accessories that carry the flag are
    demoted by name); None means the store has none and the name, type and tags decide."""
    demoted = bool(re.search(r"\b(board|reusable spool|swatch(es)?)\b", name, re.I))
    if is_filament_flag is True and not demoted:
        return "filament"
    text = " ".join([name, product_type or "", *categories])
    if is_filament_flag is None and not NON_FILAMENT_RE.search(name) and (FILAMENT_HINT_RE.search(text) or MATERIAL_RE.search(name)):
        return "filament"
    if _match(CONSUMABLE_TYPES, text) and not re.search(r"\b(sensor|connector|bushings?|assembly|bracket|mount|guide)\b", name, re.I):
        return "consumable"
    if _match(PART_TYPES, text):
        return "part"
    if re.search(r"\b(spare|replacement|accessor)", text, re.I) and not re.search(r"\bprinter\b", name, re.I):
        return "part"
    # "Right Side Panel - P2S": a printer model plus other words is a part for it; a bare model name is the printer itself.
    if MODEL_RE.search(name) and not re.search(r"\b(printer|combo|bundle)\b", name, re.I):
        rest = re.sub(r"\b(bambu|lab|for|series|pro|-)\b|[-/()]", " ", MODEL_RE.sub(" ", name), flags=re.I)
        if rest.strip():
            return "part"
    return "other"


def detect_weight_g(text: str) -> int | None:
    m = re.search(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(kg|g)\b", text or "", re.I)
    if not m:
        return None
    n = float(m.group(1))
    return int(round(n * 1000)) if m.group(2).lower() == "kg" else int(round(n))


def detect_diameter_mm(texts: Iterable[str]) -> float | None:
    for t in texts:
        m = re.search(r"(?<![\d.])(1\.75|2\.85|3\.0?)\s*mm\b", t or "", re.I)
        if m:
            return float(m.group(1))
    return None


def detect_spool(text: str) -> bool | None:
    if re.search(r"\brefill|without spool|no spool|spoolless", text or "", re.I):
        return False
    if re.search(r"with spool|\bspool\b", text or "", re.I):
        return True
    return None


def detect_subtype(name: str) -> str | None:
    found = [w for w in SUBTYPE_WORDS if re.search(rf"(?<![\w]){re.escape(w)}(?![\w])", name, re.I)]
    return max(found, key=len) if found else None


_PACK_RES = [re.compile(r"(?:pack|set|box|bag|lot) of\s*(\d+)", re.I), re.compile(r"(\d+)\s*[- ]?(?:pcs?|pieces?|pack|pk|units?|count|ct)\b", re.I)]


def pack_quantity(texts: Iterable[str]) -> int | None:
    """Units in a pack from text like '10pcs', 'pack of 5' or '3-pack'. None when no size is stated (never a guess)."""
    for t in texts:
        for rx in _PACK_RES:
            m = rx.search(t or "")
            if m and 1 <= int(m.group(1)) <= 100000:
                return int(m.group(1))
    return None


def _enrich_filament_variant(v: Variant) -> None:
    texts = [val for k, val in v.options.items() if not re.search(r"colou?r", k, re.I)]
    if v.title:
        texts.append(v.title)
    joined = " ".join(texts)
    v.weight_g = detect_weight_g(joined)
    v.with_spool = detect_spool(joined)


def finish_product(*, kind: ProductKind, common: dict[str, Any], name: str, description: str | None, categories: list[str],
                   variants: list[Variant], default_diameter: float | None) -> Product:
    if kind == "filament":
        for v in variants:
            _enrich_filament_variant(v)
        mat = MATERIAL_RE.search(name)
        colours: dict[str, Colour] = {}
        for v in variants:
            if v.colour:
                colours.setdefault(v.colour.name.lower(), v.colour)
        return Filament(**common, material=mat.group(1).upper() if mat else None, subtype=detect_subtype(name),
                        diameter_mm=detect_diameter_mm([name, description or ""] + [v.title or "" for v in variants]) or default_diameter,
                        weights_g=sorted({v.weight_g for v in variants if v.weight_g}), colours=list(colours.values()),
                        with_spool=shared_value(v.with_spool for v in variants))
    option_text = " ".join(val for v in variants for k, val in v.options.items() if re.search(r"compat|printer|model|device", k, re.I))
    models = detect_models(f"{name} {option_text} {description or ''}")
    text = f"{name} {' '.join(categories)}"
    if kind == "consumable":
        return Consumable(**common, consumable_type=_match(CONSUMABLE_TYPES, text), compatible_models=models)
    if kind == "part":
        return Part(**common, part_type=_match(PART_TYPES, text), compatible_models=models)
    return Product(**common)


def _file_into(p: Product, cat: TypedCatalogue) -> None:
    bucket = {"filament": cat.filaments, "part": cat.parts, "consumable": cat.consumables}.get(p.kind, cat.other)
    bucket.append(p)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------------------------------------------- Bambu


def bambu_variant(sku: dict, currency: str) -> Variant:
    options: dict[str, str] = {}
    swatch: str | None = None
    colour: Colour | None = None
    for prop in sku.get("productSkuPropertyList") or []:
        key, val = prop.get("propertyKey"), prop.get("propertyValue")
        if key and val is not None:
            options[str(key)] = str(val)
            if re.search(r"colou?r", str(key), re.I):
                swatch = prop.get("colorUrl") or None
                colour = parse_colour(str(val), swatch)
    price, discount = to_float(sku.get("price")), to_float(sku.get("discountPrice"))
    current, was = (discount, price) if discount is not None else (price, None)   # discountPrice is the current price; price the undiscounted one
    sold_out = sku.get("isSoldOut")
    sku_id = sku.get("id")
    return Variant(sku_id=str(sku_id) if sku_id is not None else None, sku_code=sku.get("skuCode"), title=" / ".join(options.values()) or None,
                   price=current, compare_at_price=was, currency=currency, in_stock=(not sold_out) if isinstance(sold_out, bool) else None,
                   options=options, image_url=(sku.get("mediaFile") or {}).get("url"), colour=colour)


def build_bambu_product(raw: dict, *, base_url: str, currency: str) -> Product:
    slug = raw["seoCode"]
    detail = raw.get("detail") or {}
    name = str(raw.get("name") or detail.get("name") or slug)
    description = (strip_html(detail.get("description")) or detail.get("seoMetaDescription") or detail.get("subTitle")
                   or strip_html(detail.get("productFeatures")))
    variants = [bambu_variant(s, currency) for s in (detail.get("productSkuList") or []) if isinstance(s, dict)]
    lo, hi, stock = price_range(variants)
    media = detail.get("mediaFiles") or []
    common: dict[str, Any] = dict(
        source=raw.get("_source", "bambu"), slug=slug, name=name, url=detail.get("seoUrlHandle") or f"{base_url.rstrip('/')}/products/{slug}",
        description=description, image_url=(media[0].get("url") if media and isinstance(media[0], dict) else None), vendor="Bambu Lab",
        variants=variants, price_min=lo, price_max=hi, in_stock=stock, detail_status=raw.get("detail_status"),
        discovery_sources=list(raw.get("discovery_sources") or []))
    flag = bool(detail.get("isFilament")) if detail else None      # no detail = no flag: the name decides
    kind = classify(name, [], None, is_filament_flag=flag)
    return finish_product(kind=kind, common=common, name=name, description=description, categories=[], variants=variants, default_diameter=1.75)


def build_bambu_catalogue(raw: dict, *, source: str, label: str, base_url: str, currency: str, region: str) -> TypedCatalogue:
    cat = TypedCatalogue(source=source, label=label, source_url=base_url, currency=currency, region=region,
                         generated_at=raw.get("generated_at_local") or time.strftime("%Y-%m-%d %H:%M:%S"))
    for item in raw.get("products", []):
        if item.get("seoCode"):
            _file_into(build_bambu_product({**item, "_source": source}, base_url=base_url, currency=currency), cat)
    return cat


# ---------------------------------------------------------------------------------------------------------------- Shopify


def shopify_variant(v: dict, option_names: list[str], images_by_id: dict[Any, str], currency: str) -> Variant:
    options: dict[str, str] = {}
    for i, opt_name in enumerate(option_names, 1):
        val = v.get(f"option{i}")
        if val and opt_name and not (opt_name == "Title" and val == "Default Title"):
            options[opt_name] = str(val)
    title = None if v.get("title") == "Default Title" else v.get("title")
    grams, avail, sku_id = v.get("grams"), v.get("available"), v.get("id")
    colour = None
    for k, val in options.items():
        if re.search(r"colou?r", k, re.I):
            colour = parse_colour(val)
    return Variant(sku_id=str(sku_id) if sku_id is not None else None, sku_code=v.get("sku") or None, title=title,
                   price=to_float(v.get("price")), compare_at_price=to_float(v.get("compare_at_price")), currency=currency,
                   in_stock=avail if isinstance(avail, bool) else None, options=options,
                   image_url=(v.get("featured_image") or {}).get("src") or images_by_id.get(v.get("id")),
                   grams=int(grams) if isinstance(grams, (int, float)) and grams else None, colour=colour)


def published_hex(raw: dict) -> tuple[str | None, str | None]:
    """(hex, picture URL) a one-colour Shopify product publishes: "#RRGGBB" in the description, else in a picture's filename."""
    srcs = [i.get("src") or "" for i in raw.get("images") or []]
    card = next((s for s in srcs if re.search(r"[_-]man(?:-gem)?[_.]", s.split("/")[-1])), None)
    text = set(h.upper() for h in re.findall(r"#([0-9a-fA-F]{6})\b", raw.get("body_html") or ""))
    names = set(h for s in srcs for h in re.findall(r"_([0-9A-F]{6})(?=[_.])", s.split("?")[0].split("/")[-1]))
    found = text or names
    return ("#" + found.pop() if len(found) == 1 else None), card


def build_shopify_product(raw: dict, *, source: str, base_url: str, currency: str, default_diameter_mm: float | None = None) -> Product:
    handle = raw.get("handle") or str(raw.get("id"))
    name = str(raw.get("title") or handle)
    tags = raw.get("tags") or []
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",")]
    categories, product_type = uniq(tags), raw.get("product_type") or None
    description = strip_html(raw.get("body_html"))
    option_names = [o.get("name") for o in (raw.get("options") or [])]
    images = raw.get("images") or []
    by_variant: dict[Any, str] = {}
    for img in images:
        for vid in img.get("variant_ids") or []:
            by_variant.setdefault(vid, img.get("src"))
    variants = [shopify_variant(v, option_names, by_variant, currency) for v in (raw.get("variants") or []) if isinstance(v, dict)]
    lo, hi, stock = price_range(variants)
    if classify(name, uniq(tags), raw.get("product_type")) == "filament" and not any(v.colour for v in variants):
        hexv, card = published_hex(raw)
        cname = re.sub(r"(?i)\b(PLA\+?|PETG|PCTG|ABS|ASA|TPU|95A|Pro|Matte|Silk)(?![\w+])|\b1(\.0)?kg\b", "", name)
        for v in variants:
            v.colour = Colour(name=" ".join(cname.split()) or name, hex=hexv)
            v.image_url = v.image_url or card
    common: dict[str, Any] = dict(
        source=source, slug=handle, name=name, url=f"{base_url.rstrip('/')}/products/{handle}", description=description,
        image_url=(raw.get("image") or {}).get("src") or (images[0].get("src") if images else None), vendor=raw.get("vendor") or None,
        product_type=product_type, categories=categories, variants=variants, price_min=lo, price_max=hi, in_stock=stock,
        created_at=raw.get("created_at"), updated_at=raw.get("updated_at"), detail_status="ok",
        discovery_sources=[f"{base_url.rstrip('/')}/products.json"])
    kind = classify(name, categories, product_type)
    return finish_product(kind=kind, common=common, name=name, description=description, categories=categories, variants=variants,
                          default_diameter=default_diameter_mm)


def build_shopify_catalogue(products: list[dict], *, source: str, label: str, base_url: str, currency: str, region: str,
                            default_diameter_mm: float | None = None) -> TypedCatalogue:
    cat = TypedCatalogue(source=source, label=label, source_url=f"{base_url.rstrip('/')}/products.json", currency=currency, region=region,
                         generated_at=time.strftime("%Y-%m-%d %H:%M:%S"))
    for raw in products:
        _file_into(build_shopify_product(raw, source=source, base_url=base_url, currency=currency, default_diameter_mm=default_diameter_mm), cat)
    return cat
