"""Shopify's variant weight: the printed model (no purge, tower or supports) plus the parts that are not printed."""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.dependencies import get_config, get_db
from app.api.routes import variant_sources
from app.core.config import AppConfig
from app.core.exceptions import InvalidOperationError
from app.models.parts import Part, ProductPartSlot, ProductPartSlotPart
from app.models.product import Product, Variant
from app.models.production import PrintStatistics
from app.models.slicing import SliceJob
from app.services.assisted import slicing as assisted_slicing
from app.services.shopify import synchronisation, writeback

router = APIRouter()

MUTATION = """mutation($productId: ID!, $variants: [ProductVariantsBulkInput!]!) {
  productVariantsBulkUpdate(productId: $productId, variants: $variants) { userErrors { message } } }"""


def _part_weights(cfg: AppConfig) -> dict[str, float]:
    try:
        return json.loads((cfg.data_dir / "part_weights.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def waste_fraction(waste: dict) -> float:
    """Share of the extruded length that does not end up in the model."""
    total = waste.get("total_mm") or 0
    extra = sum(v for k, v in (waste.get("features_mm") or {}).items()
                if any(w in k.lower() for w in ("support", "brim", "skirt")))
    return min(1.0, (waste.get("tower_mm", 0) + waste.get("purged_mm", 0) + extra) / total) if total else 0.0


def preview(db: Session, cfg: AppConfig, product_id: int) -> dict:
    stats = next((s for s in db.scalars(select(PrintStatistics).where(PrintStatistics.product_id == product_id)
                  .order_by(PrintStatistics.id.desc())) if (s.configuration_json or {}).get("assisted")), None)
    if stats is None:
        raise InvalidOperationError("slice this product first")
    job = db.get(SliceJob, stats.slice_job_id)
    waste = (job.result_json or {}).get("waste") if job else None
    if not waste or not waste.get("total_mm"):
        raise InvalidOperationError("this slice has no waste measurement; slice the product again")
    keep = 1 - waste_fraction(waste)
    costs = assisted_slicing.variant_costs(db, cfg, product_id, stats.id)
    if costs["stale"]:
        raise InvalidOperationError("the product changed since this slice; slice it again")
    known = _part_weights(cfg)
    parts = []
    for slot in db.scalars(select(ProductPartSlot).where(ProductPartSlot.product_id == product_id)):
        options = db.scalars(select(Part).join(ProductPartSlotPart, ProductPartSlotPart.part_id == Part.id)
                             .where(ProductPartSlotPart.slot_id == slot.id))
        parts += [{"id": p.id, "name": p.name, "quantity": slot.quantity, "grams": known.get(str(p.id)), "slot": slot.id} for p in options]
    heaviest: dict[int, float] = {}
    for p in parts:
        heaviest[p["slot"]] = max(heaviest.get(p["slot"], 0), (p["grams"] or 0) * p["quantity"])
    extra = sum(heaviest.values())
    rows = []
    for v in costs["variants"]:
        grams = [r["weight_g"] if r["weight_g"] is not None else r["sliced_weight_g"] for r in v["slots"]]
        printed = None if not grams or None in grams else sum(float(g) for g in grams) * keep
        own = variant_sources.read(cfg).get(str(v["variant_id"]))
        if own:                                  # a different print: only its own slice says what it weighs
            found = variant_sources.latest_job(db, own)
            printed = found.filament_grams * (1 - waste_fraction(found.result_json["waste"])) if found else None
        rows.append({"id": v["variant_id"], "title": v["variant_title"], "printed_g": None if printed is None else round(printed, 1),
                     "parts_g": round(extra, 1), "total_g": None if printed is None else round(printed + extra, 1)})
    return {"variants": rows, "parts": parts, "missing": sorted({p["name"] for p in parts if p["grams"] is None})}


class WeightsIn(BaseModel):
    grams: dict[int, float]      # part id -> grams each


@router.get("/api/weights/{product_id}")
def show(product_id: int, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict:
    return preview(db, cfg, product_id)


@router.put("/api/weights/parts")
def save_parts(body: WeightsIn, cfg: AppConfig = Depends(get_config)) -> dict[str, bool]:
    known = _part_weights(cfg) | {str(k): v for k, v in body.grams.items() if 0 <= v < 100_000}
    (cfg.data_dir / "part_weights.json").write_text(json.dumps(known), encoding="utf-8")
    return {"saved": True}


@router.post("/api/weights/{product_id}/write")
def write(product_id: int, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict[str, int]:
    writeback.require_writes_allowed(cfg, db)
    data = preview(db, cfg, product_id)
    if data["missing"]:
        raise InvalidOperationError("give a weight for: " + ", ".join(data["missing"]))
    rows = [(db.get(Variant, r["id"]), r["total_g"]) for r in data["variants"] if r["total_g"] is not None]
    reply = synchronisation.make_client(cfg.shopify).execute(MUTATION, {
        "productId": db.get(Product, product_id).shopify_gid,
        "variants": [{"id": v.shopify_gid, "inventoryItem": {"measurement": {"weight": {"value": g, "unit": "GRAMS"}}}} for v, g in rows]})
    errors = ((reply.get("data") or reply).get("productVariantsBulkUpdate") or {}).get("userErrors")
    if errors:
        raise InvalidOperationError("Shopify refused: " + "; ".join(e["message"] for e in errors))
    for v, g in rows:
        v.weight_value, v.weight_unit = g, "GRAMS"
    db.commit()
    return {"written": len(rows)}
