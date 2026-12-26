"""Filesystem, Shopify and matching tools (read-mostly). Each one reuses the same code the UI uses."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.api.routes import assets as assets_routes
from app.api.routes import matching as matching_routes
from app.api.routes import products as products_routes
from app.core.exceptions import InvalidOperationError, NotFoundError
from app.models.asset import Asset
from app.models.matching import ProductAsset
from app.models.product import Product, Variant
from app.models.scan import Archive
from app.services.agent.tools.base import NoArgs, ToolContext, ToolError, ToolRegistry, call_route, tool
from app.services.asset_indexer.deduplication import duplicate_groups
from app.services.matching import confirmation, matcher
from app.services.matching.scoring import build_asset_profile, build_product_profile, score_pair, tier
from app.utils.paths import is_within

Page = Field(1, ge=1, description="page number, starting at 1")
PageSize = Field(20, ge=1, le=50, description="results per page (max 50)")


def _slim_asset(a: dict[str, Any]) -> dict[str, Any]:
    keep = ("id", "filename", "extension", "category", "virtual_path", "source_type", "file_size", "availability_status",
            "inspected", "triangle_count", "dimensions", "units", "duplicate_count")
    out = {k: a.get(k) for k in keep}
    out["sha256"] = (a.get("sha256") or "")[:12] or None  # short form; the full hash is never needed to reason
    return out


def register(reg: ToolRegistry) -> None:
    # ------------------------------------------------------------------ filesystem
    class SearchAssets(BaseModel):
        q: str | None = Field(None, description="text to find in the file name or path")
        extension: str | None = Field(None, description="e.g. stl, 3mf, step")
        category: str | None = Field(None, description="mesh, cad, print, ... (see the file-format registry)")
        availability: Literal["available", "missing", "inaccessible"] | None = "available"
        duplicates_only: bool = False
        page: int = Page
        page_size: int = PageSize

    @tool(reg, "search_assets", "Search the indexed file catalogue by name/path, type or category. Read-only.",
          SearchAssets, "filesystem", external_text=True)
    def search_assets(ctx: ToolContext, a: SearchAssets) -> Any:
        with ctx.db() as s:
            r = call_route(assets_routes.list_assets, q=a.q, extension=a.extension, category=a.category,
                           availability=a.availability, source_type=None, archive_id=None, folder=None,
                           duplicates_only=a.duplicates_only, sort="filename", order="asc", page=a.page,
                           page_size=a.page_size, db=s)
            return {"total": r["total"], "page": r["page"], "items": [_slim_asset(i) for i in r["items"]]}

    class AssetId(BaseModel):
        asset_id: int = Field(..., ge=1)

    @tool(reg, "inspect_asset", "Re-read a file's geometry metadata (dimensions, triangle count, units) from disk and return it.",
          AssetId, "filesystem", external_text=True, mutates=True)
    def inspect_asset(ctx: ToolContext, a: AssetId) -> Any:
        with ctx.db() as s:
            r = call_route(assets_routes.inspect_asset, a.asset_id, db=s, config=ctx.cfg, registry=ctx.rt.registry)
            return {**_slim_asset(r), "metadata": r.get("metadata"), "scan_error": r.get("scan_error")}

    @tool(reg, "get_asset_metadata", "Get one catalogued file: metadata, linked products and duplicates. Read-only.",
          AssetId, "filesystem", external_text=True)
    def get_asset_metadata(ctx: ToolContext, a: AssetId) -> Any:
        with ctx.db() as s:
            r = call_route(assets_routes.get_asset, a.asset_id, db=s)
            return {**_slim_asset(r), "metadata": r.get("metadata"), "scan_error": r.get("scan_error"),
                    "linked_products": r.get("linked_products"), "duplicates": (r.get("duplicates") or [])[:20]}

    class Dups(BaseModel):
        limit: int = Field(20, ge=1, le=50)
        offset: int = Field(0, ge=0)

    @tool(reg, "find_duplicate_assets", "List groups of files with identical content (same SHA-256), including inside archives.",
          Dups, "filesystem", external_text=True)
    def find_duplicates(ctx: ToolContext, a: Dups) -> Any:
        with ctx.db() as s:
            total, groups = duplicate_groups(s, limit=a.limit, offset=a.offset)
            return {"total_groups": total, "groups": groups}

    class ScanDir(BaseModel):
        roots: list[str] = Field(..., min_length=1, max_length=5, description="directories to scan; must be inside the configured scan roots")
        full_verify: bool = Field(False, description="re-hash every file (slow)")

    @tool(reg, "scan_directory", "Index the files under one or more configured directories (including inside archives). Runs as a background job; returns the job id.",
          ScanDir, "filesystem", mutates=True)
    def scan_directory(ctx: ToolContext, a: ScanDir) -> Any:
        roots = ctx.rt.validated_scan_roots(a.roots)
        jid = ctx.rt.enqueue(ctx, "scan_directory", {"roots": roots, "full_verify": a.full_verify})
        return {"job_id": jid, "note": "scan started as a background job; use get_job_status to follow it"}

    class ScanArchive(BaseModel):
        archive_id: int | None = Field(None, description="id of an indexed archive")
        path: str | None = Field(None, description="path of an indexed archive file")

    @tool(reg, "scan_archive", "Report what is indexed inside one archive (entries, status, problems). Re-indexing is done by scan_directory on its folder.",
          ScanArchive, "filesystem", external_text=True)
    def scan_archive(ctx: ToolContext, a: ScanArchive) -> Any:
        if a.archive_id is None and not a.path:
            raise ToolError("give archive_id or path")
        with ctx.db() as s:
            q = select(Archive)
            q = q.where(Archive.id == a.archive_id) if a.archive_id else q.where(Archive.physical_path == a.path)
            arch = s.scalars(q).first()
            if arch is None:
                raise ToolError("that archive is not in the index; run scan_directory on its folder first")
            n = s.scalar(select(func.count(Asset.id)).where(Asset.archive_id == arch.id)) or 0
            sample = s.scalars(select(Asset).where(Asset.archive_id == arch.id).order_by(Asset.internal_path).limit(30)).all()
            return {"archive_id": arch.id, "physical_path": arch.physical_path, "scan_status": arch.scan_status,
                    "entries_indexed": n, "sample": [{"id": x.id, "internal_path": x.internal_path, "category": x.category,
                                                      "file_size": x.file_size} for x in sample]}

    # ------------------------------------------------------------------ Shopify (read-only)
    class SearchProducts(BaseModel):
        q: str | None = Field(None, description="matches title, handle, vendor or any variant SKU")
        status: Literal["ACTIVE", "DRAFT", "ARCHIVED", "UNLISTED"] | None = None
        sku: str | None = Field(None, description="exact SKU")
        missing_sku: bool = False
        page: int = Page
        page_size: int = PageSize

    def _slim_product(p: dict[str, Any]) -> dict[str, Any]:
        keep = ("id", "title", "handle", "vendor", "product_type", "status", "tags", "variant_count", "skus", "price_min",
                "price_max", "currency", "match_status")
        return {k: p.get(k) for k in keep}

    @tool(reg, "search_shopify_products", "Search the local copy of the Shopify catalogue (read-only). Includes each product's match status.",
          SearchProducts, "shopify", external_text=True)
    def search_shopify_products(ctx: ToolContext, a: SearchProducts) -> Any:
        with ctx.db() as s:
            r = call_route(products_routes.list_products, q=a.q, status=a.status, product_type=None, sku=a.sku,
                           remote_state="present", missing_sku=a.missing_sku, sort="title", order="asc", page=a.page,
                           page_size=a.page_size, db=s, config=ctx.cfg)
            return {"total": r["total"], "page": r["page"], "items": [_slim_product(i) for i in r["items"]]}

    class ProductId(BaseModel):
        product_id: int = Field(..., ge=1)

    @tool(reg, "get_shopify_product", "Get one product with its variants, tags and linked files.",
          ProductId, "shopify", external_text=True)
    def get_shopify_product(ctx: ToolContext, a: ProductId) -> Any:
        with ctx.db() as s:
            r = call_route(products_routes.get_product, a.product_id, db=s, config=ctx.cfg)
            out = _slim_product(r)
            out.update(linked_assets=r.get("linked_assets"), variants=r.get("variants"),
                       description=(r.get("description") or "")[:600])
            for v in out["variants"] or []:
                v.pop("shopify_gid", None), v.pop("options", None), v.pop("remote_state", None)
            return out

    class VariantId(BaseModel):
        variant_id: int = Field(..., ge=1)

    @tool(reg, "get_shopify_variant", "Get one product variant (SKU, price, options).", VariantId, "shopify", external_text=True)
    def get_shopify_variant(ctx: ToolContext, a: VariantId) -> Any:
        with ctx.db() as s:
            v = s.get(Variant, a.variant_id)
            if v is None:
                raise ToolError("variant not found")
            p = s.get(Product, v.product_id)
            return {"variant_id": v.id, "product_id": v.product_id, "product_title": p.title if p else None, "sku": v.sku,
                    "title": v.title, "price": v.price, "currency": v.currency, "options": v.options_json}

    class SyncShopify(BaseModel):
        full: bool = Field(False, description="also detect products deleted in Shopify (slower)")

    @tool(reg, "sync_shopify_catalogue", "Copy the Shopify catalogue into the local database (read-only towards Shopify). Runs as a background job.",
          SyncShopify, "shopify", mutates=True)
    def sync_shopify(ctx: ToolContext, a: SyncShopify) -> Any:
        if not ctx.cfg.shopify.enabled:
            raise ToolError("Shopify is not enabled in the configuration")
        jid = ctx.rt.enqueue(ctx, "shopify_sync", {"full": a.full})
        return {"job_id": jid, "note": "sync started as a background job; use get_job_status to follow it"}

    # ------------------------------------------------------------------ matching
    class FindCandidates(BaseModel):
        product_ids: list[int] = Field(..., min_length=1, max_length=50, description="products to (re)evaluate")
        include_confirmed: bool = False

    def _candidates_for(ctx: ToolContext, s: Any, pid: int) -> list[dict[str, Any]]:
        rows = s.scalars(select(ProductAsset).where(ProductAsset.product_id == pid, ProductAsset.status == "suggested")
                         .order_by(ProductAsset.match_score.desc()).limit(8)).all()
        assets = {x.id: x for x in s.scalars(select(Asset).where(Asset.id.in_([r.asset_id for r in rows])))} if rows else {}
        return [{"link_id": r.id, "asset_id": r.asset_id, "filename": assets[r.asset_id].filename if r.asset_id in assets else None,
                 "virtual_path": assets[r.asset_id].virtual_path if r.asset_id in assets else None,
                 "score": r.match_score, "tier": (r.explanation_json or {}).get("tier"),
                 "reasons": [{"signal": sg.get("signal"), "points": sg.get("points")}
                             for sg in (r.explanation_json or {}).get("signals", []) if sg.get("points")][:6]} for r in rows]

    @tool(reg, "find_product_asset_candidates",
          "Run the matching engine for specific products and return the best candidate files with scores and reasons. Scores are rule-based, not probabilities.",
          FindCandidates, "matching", external_text=True, mutates=True)
    def find_candidates(ctx: ToolContext, a: FindCandidates) -> Any:
        with ctx.db() as s:
            stats = matcher.suggest(s, ctx.cfg.matching, a.product_ids, a.include_confirmed, actor_type="ai_tool_call",
                                    actor_id=ctx.actor_id)
            s.commit()
            titles = {p.id: p.title for p in s.scalars(select(Product).where(Product.id.in_(a.product_ids)))}
            return {"run": {k: v for k, v in stats.items() if isinstance(v, (int, float, str))},
                    "products": [{"product_id": pid, "title": titles.get(pid), "candidates": _candidates_for(ctx, s, pid)}
                                 for pid in a.product_ids if pid in titles]}

    class EvalMatch(BaseModel):
        product_id: int = Field(..., ge=1)
        asset_id: int = Field(..., ge=1)

    @tool(reg, "evaluate_product_asset_match", "Score one specific product/file pair and explain the score signal by signal. Does not change anything.",
          EvalMatch, "matching", external_text=True)
    def evaluate_match(ctx: ToolContext, a: EvalMatch) -> Any:
        with ctx.db() as s:
            p, asset = s.get(Product, a.product_id), s.get(Asset, a.asset_id)
            if p is None or asset is None:
                raise ToolError("product or asset not found")
            variants = list(s.scalars(select(Variant).where(Variant.product_id == p.id)))
            from app.services.matching.evidence import load_evidence
            ev = load_evidence(s, ctx.cfg.matching, [p.id])
            res = score_pair(build_product_profile(p, variants, ctx.cfg.matching, ev), build_asset_profile(asset, ctx.cfg.matching, ev),
                             ctx.cfg.matching, ev)
            existing = s.scalars(select(ProductAsset).where(ProductAsset.product_id == p.id, ProductAsset.asset_id == asset.id)).first()
            return {"product": p.title, "asset": asset.virtual_path, "score": round(res.score, 1), "tier": tier(res.score, ctx.cfg.matching),
                    "signals": [sg.as_dict() for sg in res.signals],
                    "existing_link": {"link_id": existing.id, "status": existing.status} if existing else None}

    class LinkAction(BaseModel):
        link_id: int = Field(..., ge=1, description="id of the suggested link (from find_product_asset_candidates)")
        relationship_type: Literal["primary_model", "additional_component", "variant_model", "shared_model", "reference_asset"] | None = None

    def _confirm_escalation(ctx: ToolContext, a: LinkAction) -> str | None:
        # "Confirm high-confidence matches: configurable". Even when set to automatic, only a high-tier score skips approval.
        with ctx.db() as s:
            row = s.get(ProductAsset, a.link_id)
            if row is None or (row.match_score or 0) < ctx.cfg.matching.high_threshold:
                return "the match score is below the high-confidence threshold"
        return None

    @tool(reg, "confirm_product_asset_match", "Confirm that a suggested file belongs to a product. Confirmed links are permanent.",
          LinkAction, "matching", default_level="approval", mutates=True, escalate=_confirm_escalation,
          summarise=lambda a: f"Confirm match #{a.link_id} as a permanent product-file link")
    def confirm_match(ctx: ToolContext, a: LinkAction) -> Any:
        with ctx.db() as s:
            row = confirmation.confirm(s, a.link_id, actor=ctx.actor_id, relationship_type=a.relationship_type)
            return matching_routes.link_dict(row, s.get(Asset, row.asset_id))

    class RejectAction(BaseModel):
        link_id: int = Field(..., ge=1)

    @tool(reg, "reject_product_asset_match", "Reject a suggested match. Rejected pairs are never suggested again.",
          RejectAction, "matching", default_level="approval", mutates=True,
          summarise=lambda a: f"Reject match #{a.link_id}; it will not be suggested again")
    def reject_match(ctx: ToolContext, a: RejectAction) -> Any:
        with ctx.db() as s:
            row = confirmation.reject(s, a.link_id, actor=ctx.actor_id)
            return matching_routes.link_dict(row, s.get(Asset, row.asset_id))

    class ProductsWithoutModel(BaseModel):
        status: Literal["not_evaluated", "unmatched", "low_confidence", "review", "confirmed", "no_local_model", "externally_manufactured", "excluded"] | None = None
        page: int = Page
        page_size: int = PageSize

    @tool(reg, "list_products_by_match_status", "List products by matching state, e.g. products with several possible model matches (needs_review) or none.",
          ProductsWithoutModel, "matching", external_text=True)
    def list_by_status(ctx: ToolContext, a: ProductsWithoutModel) -> Any:
        with ctx.db() as s:
            ids = list(s.scalars(select(Product.id).where(Product.remote_state == "present").order_by(Product.title)))
            statuses = matcher.match_statuses(s, ids, ctx.cfg.matching)
            counts: dict[str, int] = {}
            for st in statuses.values():
                counts[st] = counts.get(st, 0) + 1
            wanted = [i for i in ids if a.status is None or statuses[i] == a.status]
            page = wanted[(a.page - 1) * a.page_size: a.page * a.page_size]
            titles = {p.id: p.title for p in s.scalars(select(Product).where(Product.id.in_(page)))} if page else {}
            return {"counts_by_status": counts, "total": len(wanted),
                    "items": [{"product_id": i, "title": titles.get(i), "match_status": statuses[i]} for i in page]}
