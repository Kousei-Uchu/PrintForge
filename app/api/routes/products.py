from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import String, cast, func, select, text
from sqlalchemy.orm import Session

from app.api.dependencies import get_config, get_db
from app.core.config import AppConfig
from app.models.audit_log import record_audit
from app.models.product import Product, ShopifySyncRun, Variant
from app.services.matching.matcher import match_statuses
from app.services.shopify.client import ShopifyError
from app.services.shopify.queries import SHOP_QUERY
from app.services.shopify.synchronisation import SyncManager, load_credentials, make_client

router = APIRouter(prefix="/api", tags=["shopify"])


def get_sync_manager(request: Request) -> SyncManager:
    return request.app.state.sync_manager


class SyncRequest(BaseModel):
    full: bool = False


def _variant(v: Variant) -> dict[str, Any]:
    return {"id": v.id, "shopify_gid": v.shopify_gid, "sku": v.sku, "title": v.title, "position": v.position,
            "price": str(v.price) if v.price is not None else None, "currency": v.currency,
            "options": v.options_json, "remote_state": v.remote_state, "shopify_updated_at": v.shopify_updated_at}


def _summary(p: Product, variants: list[Variant], match_status: str = "not_evaluated") -> dict[str, Any]:
    live = [v for v in variants if v.remote_state == "present"]
    prices = [v.price for v in live if v.price is not None]
    meta = p.metadata_json or {}
    return {
        "id": p.id, "shopify_gid": p.shopify_gid, "title": p.title, "handle": p.handle, "vendor": p.vendor,
        "product_type": p.product_type, "status": p.status, "tags": p.tags_json or [], "collections": p.collections_json or [],
        "image_url": meta.get("featured_image_url"), "variant_count": len(live),
        "skus": [v.sku for v in live if v.sku], "missing_sku_count": sum(1 for v in live if not v.sku),
        "price_min": str(min(prices)) if prices else None, "price_max": str(max(prices)) if prices else None,
        "currency": live[0].currency if live else None, "remote_state": p.remote_state,
        "shopify_updated_at": p.shopify_updated_at, "last_synced_at": p.last_synced_at,
        # Filled in by later phases (matching / slicing / production).
        "match_status": match_status, "print_status": None, "latest_print_time_s": None,
        "latest_filament_cost": None, "estimated_cost": None,
    }


def _run(r: ShopifySyncRun) -> dict[str, Any]:
    return {"id": r.id, "status": r.status, "mode": r.mode, "watermark": r.watermark, "api_version": r.api_version,
            "shop": r.shop, "stats": r.stats_json, "error": r.error_text, "created_at": r.created_at,
            "started_at": r.started_at, "finished_at": r.finished_at}


# ------------------------------------------------------------------ connection / sync

@router.get("/shopify/status")
def shopify_status(config: AppConfig = Depends(get_config)) -> dict:
    """Whether credentials are present. Never returns the token."""
    import os
    sc = config.shopify
    shop = sc.shop or os.environ.get("SHOPIFY_SHOP")
    return {"shop": shop, "token_configured": bool(os.environ.get("SHOPIFY_ACCESS_TOKEN")),
            "api_version": sc.api_version, "write_back_enabled": sc.write_back_enabled,
            "write_back_note": "Read-only unless write-back is enabled and approved (see /api/shopify/writeback/status). "
                               "Only the forge.* product metafields are ever written."}


@router.post("/shopify/validate")
def validate_credentials(request: Request, config: AppConfig = Depends(get_config)) -> dict:
    """Credential check: runs a read-only shop query. Errors never contain the token."""
    factory = getattr(request.app.state.sync_manager, "_client_factory", None)
    try:
        client = factory(lambda: False) if factory else make_client(config.shopify)
        with client:
            shop = client.execute(SHOP_QUERY)["shop"]
            return {"ok": True, "shop": shop["name"], "domain": shop["myshopifyDomain"],
                    "currency": shop["currencyCode"], "api_version": client.api_version}
    except ShopifyError as exc:
        return {"ok": False, "error": str(exc), "error_type": type(exc).__name__}


@router.post("/products/sync", status_code=202)
def start_sync(body: SyncRequest | None = None, manager: SyncManager = Depends(get_sync_manager)) -> dict:
    try:
        run_id = manager.start(full=(body.full if body else False), actor_type="user")
    except ShopifyError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"sync_id": run_id, "status": "queued"}


@router.get("/products/sync/runs")
def list_sync_runs(limit: int = Query(20, ge=1, le=100), db: Session = Depends(get_db)) -> dict:
    runs = db.scalars(select(ShopifySyncRun).order_by(ShopifySyncRun.id.desc()).limit(limit)).all()
    return {"items": [_run(r) for r in runs]}


@router.get("/products/sync/runs/{run_id}")
def get_sync_run(run_id: int, db: Session = Depends(get_db)) -> dict:
    r = db.get(ShopifySyncRun, run_id)
    if r is None:
        raise HTTPException(404, "Sync run not found")
    return _run(r)


@router.post("/products/sync/runs/{run_id}/cancel")
def cancel_sync(run_id: int, manager: SyncManager = Depends(get_sync_manager)) -> dict:
    if not manager.cancel(run_id):
        raise HTTPException(404, "No running sync with that id")
    return {"sync_id": run_id, "status": "cancelling"}


# ------------------------------------------------------------------ catalogue

@router.get("/products/stats")
def product_stats(db: Session = Depends(get_db)) -> dict:
    def grouped(col) -> dict[str, int]:
        return {k or "": n for k, n in db.execute(select(col, func.count(Product.id)).group_by(col))}

    last = db.scalar(select(ShopifySyncRun).where(ShopifySyncRun.status == "completed")
                     .order_by(ShopifySyncRun.id.desc()).limit(1))
    return {
        "total_products": db.scalar(select(func.count(Product.id))) or 0,
        "total_variants": db.scalar(select(func.count(Variant.id)).where(Variant.remote_state == "present")) or 0,
        "variants_without_sku": db.scalar(select(func.count(Variant.id)).where(
            Variant.remote_state == "present", (Variant.sku.is_(None)) | (Variant.sku == ""))) or 0,
        "duplicate_skus": db.scalar(select(func.count()).select_from(
            select(Variant.sku).where(Variant.remote_state == "present", Variant.sku.is_not(None), Variant.sku != "")
            .group_by(Variant.sku).having(func.count(Variant.id) > 1).subquery())) or 0,
        "by_status": grouped(Product.status),
        "by_remote_state": grouped(Product.remote_state),
        "last_completed_sync": _run(last) if last else None,
    }


@router.get("/products")
def list_products(
    q: str | None = Query(None, description="Matches title, handle, vendor, or any variant SKU"),
    status: str | None = None,
    product_type: str | None = None,
    sku: str | None = Query(None, description="Exact SKU of any variant"),
    collection: str | None = Query(None, description="Handle of a Shopify collection the product is in"),
    tag: str | None = Query(None, description="Exact tag"),
    remote_state: Literal["present", "missing"] | None = "present",
    missing_sku: bool = False,
    match_status: str | None = Query(None, description="Filter by match/completion status (e.g. unmatched, needs_review, confirmed). Use 'all' or omit for no filter."),
    sort: Literal["title", "shopify_updated_at", "vendor", "product_type", "status"] = "title",
    order: Literal["asc", "desc"] = "asc",
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    config: AppConfig = Depends(get_config),
) -> dict:
    stmt = select(Product)
    if q:
        sku_hit = select(Variant.product_id).where(Variant.sku.icontains(q, autoescape=True))
        stmt = stmt.where(Product.title.icontains(q, autoescape=True) | Product.handle.icontains(q, autoescape=True)
                          | Product.vendor.icontains(q, autoescape=True) | Product.id.in_(sku_hit)
                          | cast(Product.tags_json, String).icontains(q, autoescape=True)
                          | cast(Product.collections_json, String).icontains(q, autoescape=True))
    if status:
        stmt = stmt.where(Product.status == status.upper())
    if product_type:
        stmt = stmt.where(Product.product_type == product_type)
    if sku:
        stmt = stmt.where(Product.id.in_(select(Variant.product_id).where(Variant.sku == sku)))
    if collection:
        stmt = stmt.where(text("EXISTS (SELECT 1 FROM json_each(products.collections_json) je WHERE json_extract(je.value, '$.handle') = :ch)").bindparams(ch=collection))
    if tag:
        stmt = stmt.where(text("EXISTS (SELECT 1 FROM json_each(products.tags_json) je WHERE je.value = :tg)").bindparams(tg=tag))
    if remote_state:
        stmt = stmt.where(Product.remote_state == remote_state)
    if missing_sku:
        stmt = stmt.where(Product.id.in_(select(Variant.product_id).where(
            Variant.remote_state == "present", (Variant.sku.is_(None)) | (Variant.sku == ""))))
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    col = getattr(Product, sort)
    rows = db.scalars(stmt.order_by(col.desc() if order == "desc" else col.asc(), Product.id)
                      .limit(page_size).offset((page - 1) * page_size)).all()
    by_product: dict[int, list[Variant]] = {r.id: [] for r in rows}
    if rows:
        for v in db.scalars(select(Variant).where(Variant.product_id.in_(by_product)).order_by(Variant.position)):
            by_product[v.product_id].append(v)
    statuses = match_statuses(db, list(by_product), config.matching)
    items = [_summary(r, by_product[r.id], statuses[r.id]) for r in rows]
    if match_status and match_status != "all":
        want = {s.strip() for s in match_status.split(",") if s.strip()}
        items = [it for it in items if it["match_status"] in want]
        # when filtering by computed status, total reflects the filtered page result; keep simple for local use
        total = len(items) if page == 1 else total
    return {"total": total, "page": page, "page_size": page_size, "items": items}


@router.get("/products/facets")
def product_facets(db: Session = Depends(get_db)) -> dict:
    """Collections, tags and product types of the live products, with counts, for the filter lists."""
    rows = db.execute(text("""SELECT 'collection', json_extract(je.value, '$.handle'), json_extract(je.value, '$.title'), COUNT(*) FROM products, json_each(products.collections_json) je
        WHERE remote_state = 'present' GROUP BY 2 UNION ALL
        SELECT 'tag', je.value, je.value, COUNT(*) FROM products, json_each(products.tags_json) je WHERE remote_state = 'present' GROUP BY 2 UNION ALL
        SELECT 'type', product_type, product_type, COUNT(*) FROM products WHERE remote_state = 'present' AND product_type IS NOT NULL AND product_type != '' GROUP BY 2""")).all()
    out: dict[str, list] = {"collection": [], "tag": [], "type": []}
    for kind, value, label, n in rows:
        out[kind].append({"value": value, "label": label or value, "count": n})
    for v in out.values():
        v.sort(key=lambda x: str(x["label"]).lower())
    synced = db.scalar(select(func.count()).select_from(Product).where(Product.collections_json.is_not(None)))
    return {**out, "collections_synced": bool(synced)}


@router.get("/products/{product_id}")
def get_product(product_id: int, db: Session = Depends(get_db), config: AppConfig = Depends(get_config)) -> dict:
    p = db.get(Product, product_id)
    if p is None:
        raise HTTPException(404, "Product not found")
    variants = list(db.scalars(select(Variant).where(Variant.product_id == p.id).order_by(Variant.position)))
    out = _summary(p, variants, match_statuses(db, [p.id], config.matching)[p.id])
    from app.models.asset import Asset
    from app.models.matching import ProductAsset
    links = db.execute(select(ProductAsset, Asset).join(Asset, Asset.id == ProductAsset.asset_id)
                       .where(ProductAsset.product_id == p.id, ProductAsset.status != "rejected")
                       .order_by(ProductAsset.status, ProductAsset.match_score.desc())).all()
    out["linked_assets"] = [{"link_id": r.id, "status": r.status, "score": r.match_score, "variant_id": r.variant_id,
                             "relationship_type": r.relationship_type, "asset_id": a.id, "filename": a.filename,
                             "virtual_path": a.virtual_path} for r, a in links]
    out.update(description=p.description, metadata=p.metadata_json, created_at=p.created_at,
               variants=[_variant(v) for v in variants])
    return out
