"""Which products does one file look like? (D74) The same scoring as product -> files, run the other way round.

Used by Assisted mode when the owner knows the file and not the product. Nothing is saved here."""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import MatchingConfig
from app.core.exceptions import NotFoundError
from app.models.asset import Asset
from app.models.product import Product, Variant
from app.services.matching import scoring


def products_for_asset(s: Session, cfg: MatchingConfig, asset_id: int, limit: int = 10) -> list[dict[str, Any]]:
    a = s.get(Asset, asset_id)
    if a is None:
        raise NotFoundError("asset not found")
    ap = scoring.build_asset_profile(a, cfg)
    keys = ap.keys
    variants: dict[int, list[Variant]] = {}
    for v in s.scalars(select(Variant).where(Variant.remote_state == "present").order_by(Variant.position)):
        variants.setdefault(v.product_id, []).append(v)
    out: list[dict[str, Any]] = []
    for p in s.scalars(select(Product).where(Product.remote_state == "present")):
        pp = scoring.build_product_profile(p, variants.get(p.id, []), cfg)
        if not (pp.query_keys & keys):
            continue
        r = scoring.score_pair(pp, ap, cfg)
        if r.score <= 0:
            continue
        out.append({"product_id": p.id, "title": p.title, "vendor": p.vendor, "image_url": (p.metadata_json or {}).get("featured_image_url"),
                    "collections": [c.get("title") for c in (p.collections_json or [])], "score": round(r.score, 1),
                    "tier": scoring.tier(r.score, cfg), "explanation": r.explanation()})
    out.sort(key=lambda x: (-x["score"], x["title"].lower()))
    return out[:limit]
