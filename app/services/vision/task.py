"""The `vision_match` job: render thumbnails, caption them, and ask the vision model whether a model's render is the same
object as the product photo. Everything it learns is cached by content hash, so a cancelled, crashed or repeated run only does
the missing work. It never confirms a match: it adds evidence, then re-runs the (deterministic) suggestion pass.
"""
from __future__ import annotations

import logging
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.exceptions import ForgeError
from app.models.asset import Asset
from app.models.matching import ProductAsset, ProductMatchState
from app.models.product import Product
from app.models.visual import AssetThumbnail, ProductImage
from app.services.jobs.engine import JobContext, Stage, TaskType
from app.services.matching import matcher
from app.services.vision import images, render
from app.services.vision.service import VisionError, ensure_description, ensure_verdict, get_description

log = logging.getLogger("forge.vision")


class VisionMatchInput(BaseModel):
    product_ids: list[int] = Field(default_factory=list, max_length=5000)   # empty = every product still without a confirmed model
    folder_prefix: str | None = Field(None, max_length=500)                  # only caption files whose path starts with this
    asset_limit: int | None = Field(None, ge=1, le=100000)                   # default: matching.vision.run_asset_limit
    include_linked: bool = False                                              # also caption files already confirmed to a product
    verify: bool = True                                                       # run the pairwise image comparison on the shortlist
    retry_failed: bool = False                                                # re-render thumbnails that failed before


def _need_vision(ctx: JobContext) -> tuple[str, float]:
    v = ctx.cfg.matching.vision
    if not v.enabled or not v.model:
        raise ForgeError("Visual matching is off: set matching.vision.enabled: true and matching.vision.model to a vision-capable "
                         "Ollama model in config.yaml (qwen3-coder cannot read images).")
    return v.model, float(v.request_timeout)


class _Failures:
    """Counts consecutive vision-model failures; a model that keeps failing stops the job with a clear message."""

    def __init__(self, limit: int):
        self.limit, self.n, self.total, self.last = limit, 0, 0, ""

    def ok(self) -> None:
        self.n = 0

    def bad(self, exc: Exception) -> None:
        self.n += 1
        self.total += 1
        self.last = f"{type(exc).__name__}: {exc}"[:300]
        if self.n >= self.limit:
            raise ForgeError(f"{self.n} vision-model calls in a row failed; stopping. Last error: {self.last}. "
                             "Check that the model accepts images and returns JSON.") from exc


def _target_products(ctx: JobContext, s) -> list[int]:
    ids = ctx.input.get("product_ids") or []
    if ids:
        return [i for i in s.scalars(select(Product.id).where(Product.id.in_(ids), Product.remote_state == "present"))]
    flagged = set(s.scalars(select(ProductMatchState.product_id).where(ProductMatchState.flag.is_not(None))))
    confirmed = set(s.scalars(select(ProductAsset.product_id).where(ProductAsset.status == "confirmed",
                                                                   ProductAsset.relationship_type == "primary_model")))
    return [i for i in s.scalars(select(Product.id).where(Product.remote_state == "present").order_by(Product.id))
            if i not in flagged and i not in confirmed]


def _stage_products(ctx: JobContext) -> dict[str, Any]:
    """Download each product's image and caption it."""
    model, timeout = _need_vision(ctx)
    client = ctx.rt.ollama()
    fails = _Failures(ctx.cfg.matching.vision.max_consecutive_failures)
    st = {"products": 0, "images_ok": 0, "no_image": 0, "image_rejected_or_failed": 0, "captioned": 0, "caption_failed": 0}
    with ctx.session() as s:
        ids = _target_products(ctx, s)
    st["products"] = len(ids)
    for n, pid in enumerate(ids):
        ctx.check_cancel()
        with ctx.session() as s:
            p = s.get(Product, pid)
            row = images.ensure_product_image(s, ctx.cfg, p)
            if row is None:
                st["no_image"] += 1
            elif row.status != "ok":
                st["image_rejected_or_failed"] += 1
            else:
                st["images_ok"] += 1
                key = f"product:{pid}:{row.sha256}"
                if get_description(s, key, model) is None:
                    try:
                        ensure_description(s, client, model, "product", key, images.read_product_image(ctx.cfg, row), timeout)
                        st["captioned"] += 1
                        fails.ok()
                    except VisionError as exc:
                        st["caption_failed"] += 1
                        fails.bad(exc)
            s.commit()
        ctx.set_progress((n + 1) / max(1, len(ids)))
    return st


def _stage_assets(ctx: JobContext) -> dict[str, Any]:
    """Render and caption up to `asset_limit` not-yet-captioned files (one per distinct content hash)."""
    model, timeout = _need_vision(ctx)
    v = ctx.cfg.matching.vision
    limit = ctx.input.get("asset_limit") or v.run_asset_limit
    client = ctx.rt.ollama()
    fails = _Failures(v.max_consecutive_failures)
    st = {"considered": 0, "rendered": 0, "render_failed": 0, "unsupported": 0, "captioned": 0, "caption_failed": 0, "limit": limit}
    with ctx.session() as s:
        exts = [e for e in render.RENDERABLE]
        q = select(Asset.id, Asset.sha256, Asset.virtual_path).where(
            Asset.availability_status == "available", Asset.sha256.is_not(None), Asset.category.in_(ctx.cfg.matching.categories),
            Asset.extension.in_(exts + ["." + e for e in exts])).order_by(Asset.id)
        prefix = ctx.input.get("folder_prefix")
        linked: set[str] = set()
        if not ctx.input.get("include_linked"):
            linked = set(s.scalars(select(Asset.sha256).join(ProductAsset, ProductAsset.asset_id == Asset.id)
                                   .where(ProductAsset.status == "confirmed", Asset.sha256.is_not(None))))
        todo: list[int] = []
        seen: set[str] = set()
        for aid, sha, vpath in s.execute(q):
            if sha in seen or sha in linked or (prefix and not vpath.startswith(prefix)):
                continue
            seen.add(sha)
            if get_description(s, f"asset:{sha}", model) is not None:
                continue
            thumb = s.get(AssetThumbnail, sha)
            if thumb is not None and thumb.status in ("unsupported",) or (thumb is not None and thumb.status == "failed"
                                                                          and not ctx.input.get("retry_failed")):
                continue
            todo.append(aid)
            if len(todo) >= limit:
                break
    st["considered"] = len(todo)
    for n, aid in enumerate(todo):
        ctx.check_cancel()
        with ctx.session() as s:
            a = s.get(Asset, aid)
            th = images.ensure_thumbnail(s, ctx.cfg, ctx.rt.registry, a, retry_failed=bool(ctx.input.get("retry_failed")))
            if th is None or th.status != "ok":
                st["unsupported" if th is not None and th.status == "unsupported" else "render_failed"] += 1
            else:
                st["rendered"] += 1
                try:
                    ensure_description(s, client, model, "asset", f"asset:{a.sha256}", images.read_thumbnail(ctx.cfg, th), timeout)
                    st["captioned"] += 1
                    fails.ok()
                except VisionError as exc:
                    st["caption_failed"] += 1
                    fails.bad(exc)
            s.commit()
        ctx.set_progress((n + 1) / max(1, len(todo)))
    return st


def _rescore(ctx: JobContext) -> dict[str, Any]:
    ctx.check_cancel()
    with ctx.session() as s:
        ids = _target_products(ctx, s)
        stats = matcher.suggest(s, ctx.cfg.matching, ids or None, False, actor_type="background_worker", actor_id=f"job:{ctx.job_id}")
        s.commit()
    return {k: v for k, v in stats.items() if isinstance(v, (int, float))}


def _stage_verify(ctx: JobContext) -> dict[str, Any]:
    """Ask the vision model, for each product's shortlist, whether the model's render is the product."""
    st = {"pairs_checked": 0, "pairs_cached": 0, "yes": 0, "no": 0, "unsure": 0, "failed": 0, "no_thumbnail": 0}
    if not ctx.input.get("verify", True):
        return {**st, "skipped": True}
    model, timeout = _need_vision(ctx)
    v = ctx.cfg.matching.vision
    client = ctx.rt.ollama()
    fails = _Failures(v.max_consecutive_failures)
    with ctx.session() as s:
        ids = [pid for pid in _target_products(ctx, s) if (img := s.get(ProductImage, pid)) is not None and img.status == "ok"]
    for n, pid in enumerate(ids):
        ctx.check_cancel()
        with ctx.session() as s:
            p, img = s.get(Product, pid), s.get(ProductImage, pid)
            pimg = images.read_product_image(ctx.cfg, img)
            for r in matcher.shortlist(s, ctx.cfg.matching, pid, v.shortlist_size):
                a = s.get(Asset, r.asset.id)
                from app.services.vision.service import get_verdict
                if get_verdict(s, pid, img.sha256, a.sha256, model) is not None:
                    st["pairs_cached"] += 1
                    continue
                th = images.ensure_thumbnail(s, ctx.cfg, ctx.rt.registry, a)
                if th is None or th.status != "ok":
                    st["no_thumbnail"] += 1
                    continue
                try:
                    verdict = ensure_verdict(s, client, model, pid, p.title, img.sha256, pimg, a.sha256,
                                             images.read_thumbnail(ctx.cfg, th), timeout)
                    st["pairs_checked"] += 1
                    st[verdict.same_object] += 1
                    fails.ok()
                except VisionError as exc:
                    st["failed"] += 1
                    fails.bad(exc)
                s.commit()
            s.commit()
        ctx.set_progress((n + 1) / max(1, len(ids)))
    return st


VISION_MATCH = TaskType(
    name="vision_match", input_model=VisionMatchInput,
    summary="Render model thumbnails, caption them with a local vision model, and compare them with product photos to suggest matches "
            "for files whose names say nothing. Adds evidence and suggestions only; never confirms a match.",
    describe=lambda d: "Visual matching" + (f" ({len(d['product_ids'])} products)" if d.get("product_ids") else ""),
    stages=[Stage("product_images", "discovering", _stage_products),
            Stage("asset_captions", "preparing", _stage_assets),
            Stage("rescore", "matching", _rescore),
            Stage("verify", "validating", _stage_verify),
            Stage("rescore_after_verify", "matching", _rescore)],
    build_result=lambda ctx: {"summary": (f"Visual matching: {ctx.results['asset_captions']['captioned']} files captioned, "
                                          f"{ctx.results['verify'].get('pairs_checked', 0)} product/file pairs compared "
                                          f"({ctx.results['verify'].get('yes', 0)} judged the same object)."),
                              "products": ctx.results["product_images"], "assets": ctx.results["asset_captions"],
                              "verify": ctx.results["verify"], "suggestions": ctx.results["rescore_after_verify"]})
