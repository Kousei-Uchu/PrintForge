"""Typed records for what a store catalogue lists. Every source (Bambu Lab's store API, any Shopify store) is turned into these, so the
rest of Forge never cares where an item came from. Plain dataclasses: they are cached as JSON (`to_dict` / `typed_from_dict`)."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from typing import Any, Literal

# Bump when a dataclass below changes shape: caches written by an older version are ignored and fetched again.
SCHEMA_VERSION = 1

ProductKind = Literal["filament", "part", "consumable", "other"]


@dataclass
class Colour:
    name: str
    code: str | None = None          # the maker's colour code, e.g. "10100" from "Jade White (10100)"
    hex: str | None = None           # "#RRGGBB" as published by the store
    swatch_url: str | None = None    # picture of the colour (Bambu); the hex is read from it on demand, never guessed


@dataclass
class Variant:
    """One purchasable SKU: a colour, a size, a pack, a printer-model option..."""
    sku_id: str | None = None
    sku_code: str | None = None
    title: str | None = None
    price: float | None = None               # what it costs now (a discount is already applied)
    compare_at_price: float | None = None    # the higher "was" price when discounted
    currency: str | None = None              # assumed from the source's settings: neither store's feed states it
    in_stock: bool | None = None
    options: dict[str, str] = field(default_factory=dict)
    image_url: str | None = None
    grams: int | None = None                 # shipping weight (Shopify): includes packaging, NOT the filament weight
    colour: Colour | None = None             # filaments only
    weight_g: int | None = None              # filament weight parsed from "1 kg" / "250g" (filaments only)
    with_spool: bool | None = None           # False for "refill" (filaments only)


@dataclass
class Product:
    source: str
    slug: str
    name: str
    url: str
    kind: ProductKind = "other"
    description: str | None = None
    image_url: str | None = None
    vendor: str | None = None
    product_type: str | None = None
    categories: list[str] = field(default_factory=list)
    variants: list[Variant] = field(default_factory=list)
    price_min: float | None = None
    price_max: float | None = None
    in_stock: bool | None = None
    created_at: str | None = None
    updated_at: str | None = None
    detail_status: str | None = None         # Bambu: "ok" / "api_error" / "fetch_error"; Shopify: "ok"
    discovery_sources: list[str] = field(default_factory=list)


@dataclass
class Filament(Product):
    kind: ProductKind = "filament"
    material: str | None = None
    subtype: str | None = None
    diameter_mm: float | None = None
    weights_g: list[int] = field(default_factory=list)
    colours: list[Colour] = field(default_factory=list)
    with_spool: bool | None = None


@dataclass
class Part(Product):
    kind: ProductKind = "part"
    part_type: str | None = None
    compatible_models: list[str] = field(default_factory=list)


@dataclass
class Consumable(Product):
    """Something that wears out or is used up: nozzles, build plates, PTFE tubes, glue, filters..."""
    kind: ProductKind = "consumable"
    consumable_type: str | None = None
    compatible_models: list[str] = field(default_factory=list)


@dataclass
class TypedCatalogue:
    source: str
    label: str
    source_url: str
    currency: str
    region: str
    generated_at: str
    filaments: list[Filament] = field(default_factory=list)
    parts: list[Part] = field(default_factory=list)
    consumables: list[Consumable] = field(default_factory=list)
    other: list[Product] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def all_products(self) -> list[Product]:
        return [*self.filaments, *self.parts, *self.consumables, *self.other]


def _known(cls: type, data: dict) -> dict:
    names = {f.name for f in fields(cls)}
    return {k: v for k, v in data.items() if k in names}


def _variant(d: dict) -> Variant:
    d = dict(d)
    c = d.get("colour")
    d["colour"] = Colour(**_known(Colour, c)) if isinstance(c, dict) else None
    return Variant(**_known(Variant, d))


def _product(cls: type, d: dict):
    d = dict(d)
    d["variants"] = [_variant(v) for v in d.get("variants") or []]
    if cls is Filament:
        d["colours"] = [Colour(**_known(Colour, c)) for c in d.get("colours") or []]
    return cls(**_known(cls, d))


def typed_from_dict(d: dict) -> TypedCatalogue:
    """Inverse of TypedCatalogue.to_dict()."""
    return TypedCatalogue(
        source=d["source"], label=d.get("label") or d["source"], source_url=d["source_url"], currency=d.get("currency", "AUD"),
        region=d.get("region", ""), generated_at=d["generated_at"],
        filaments=[_product(Filament, x) for x in d.get("filaments", [])],
        parts=[_product(Part, x) for x in d.get("parts", [])],
        consumables=[_product(Consumable, x) for x in d.get("consumables", [])],
        other=[_product(Product, x) for x in d.get("other", [])],
    )
