"""Loads the non-path evidence the scorer can use: vision captions and verdicts, Shopify weights, sliced weights, mesh volumes.

Everything is read from the database (cached by earlier visual-matching runs and Shopify syncs); nothing here calls a model
or the network, so a plain matching run stays fast and deterministic. Evidence made with a different vision model than the
configured one is ignored when a model is configured.
"""
from __future__ import annotations

from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import MatchingConfig
from app.models.asset import Asset
from app.models.product import Variant
from app.models.production import PrintStatistics
from app.models.visual import ProductImage, VisionVerdict, VisualDescription
from app.services.matching.scoring import Evidence, caption_tokens, grams_from_shopify, ignore_set, volume_cm3
from app.services.vision.service import PROMPT_VERSION


def load_evidence(s: Session, cfg: MatchingConfig, product_ids: list[int] | None = None) -> Evidence:
    ev = Evidence()
    ign = ignore_set(cfg)
    model = cfg.vision.model

    # product image captions + verdicts are only valid for the product's *current* image (same content hash)
    img_stmt = select(ProductImage.product_id, ProductImage.sha256).where(ProductImage.status == "ok")
    if product_ids:
        img_stmt = img_stmt.where(ProductImage.product_id.in_(product_ids))
    cur = {pid: sha for pid, sha in s.execute(img_stmt) if sha}

    d_stmt = select(VisualDescription).where(VisualDescription.prompt_version == PROMPT_VERSION)
    if model:
        d_stmt = d_stmt.where(VisualDescription.model == model)
    for d in s.scalars(d_stmt.order_by(VisualDescription.id)):
        toks = caption_tokens([d.caption, d.object_type, *(d.keywords_json or [])], ign)
        if d.kind == "asset":
            ev.asset_text[d.subject_key.removeprefix("asset:")] = toks
        else:
            _, pid, sha = (d.subject_key.split(":") + ["", "", ""])[:3]
            if pid.isdigit() and cur.get(int(pid)) == sha:
                ev.product_text[int(pid)] = toks

    v_stmt = select(VisionVerdict).where(VisionVerdict.prompt_version == PROMPT_VERSION)
    if model:
        v_stmt = v_stmt.where(VisionVerdict.model == model)
    if product_ids:
        v_stmt = v_stmt.where(VisionVerdict.product_id.in_(product_ids))
    for v in s.scalars(v_stmt.order_by(VisionVerdict.id)):
        if cur.get(v.product_id) == v.product_image_sha:
            ev.verdicts[(v.product_id, v.asset_sha)] = (v.same_object, v.confidence, v.reason)

    w_stmt = select(Variant.product_id, Variant.weight_value, Variant.weight_unit).where(
        Variant.remote_state == "present", Variant.weight_value.is_not(None))
    if product_ids:
        w_stmt = w_stmt.where(Variant.product_id.in_(product_ids))
    weights: dict[int, set[float]] = defaultdict(set)
    for pid, val, unit in s.execute(w_stmt):
        g = grams_from_shopify(val, unit)
        if g:
            weights[pid].add(round(g, 2))
    ev.product_weights_g = {pid: sorted(v) for pid, v in weights.items()}

    # sliced weights: only statistics the operator has verified against the slicer (production.slicer_mapping_confirmed)
    for sha, grams, valid in s.execute(
            select(Asset.sha256, PrintStatistics.total_filament_weight_g, PrintStatistics.validation_json)
            .join(Asset, Asset.id == PrintStatistics.asset_id).where(PrintStatistics.total_filament_weight_g.is_not(None),
                                                                      Asset.sha256.is_not(None)).order_by(PrintStatistics.id)):
        if sha and grams and grams > 0 and (valid or {}).get("statistics_verified"):
            ev.asset_sliced_g[sha] = float(grams)

    if weights:
        for sha, meta, ext in s.execute(select(Asset.sha256, Asset.metadata_json, Asset.extension).where(
                Asset.availability_status == "available", Asset.category.in_(cfg.categories), Asset.sha256.is_not(None))):
            cm3 = volume_cm3(meta, cfg.assume_mesh_units)
            if cm3:
                ev.asset_solid_g[sha] = cm3 * cfg.weight_assumed_density_g_cm3
    return ev
