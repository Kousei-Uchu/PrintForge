from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.dependencies import get_config, get_db
from app.core.config import AppConfig
from app.core.exceptions import NotFoundError
from app.models.asset import Asset
from app.models.matching import ProductAsset, ProductMatchState
from app.models.product import Product, Variant
from app.models.visual import AssetThumbnail, ProductImage, VisionVerdict, VisualDescription
from app.services.vision import images as vimages
from app.services.matching import confirmation, matcher

router = APIRouter(prefix="/api/matching", tags=["matching"])

TIER_RANGES = {"any": (0, 1e9), "high": (90, 1e9), "review": (70, 90), "low": (40, 70)}


class SuggestRequest(BaseModel):
    product_ids: list[int] | None = None
    include_confirmed: bool = False


class ConfirmRequest(BaseModel):
    relationship_type: str | None = None


class LinkRequest(BaseModel):
    product_id: int
    asset_id: int
    variant_id: int | None = None
    relationship_type: str | None = None


class FlagRequest(BaseModel):
    flag: str
    note: str | None = None


def asset_info(a: Asset) -> dict[str, Any]:
    meta = a.metadata_json or {}
    return {"id": a.id, "filename": a.filename, "extension": a.extension, "category": a.category,
            "virtual_path": a.virtual_path, "source_type": a.source_type, "file_size": a.file_size,
            "sha256": a.sha256, "availability_status": a.availability_status,
            "dimensions": (meta.get("bounding_box") or {}).get("size"), "units": meta.get("units"),
            "triangle_count": meta.get("triangle_count")}


def link_dict(r: ProductAsset, a: Asset | None, also: list[str] | None = None) -> dict[str, Any]:
    return {"id": r.id, "product_id": r.product_id, "variant_id": r.variant_id, "asset_id": r.asset_id,
            "status": r.status, "relationship_type": r.relationship_type, "match_method": r.match_method,
            "score": r.match_score, "confirmed_by": r.confirmed_by, "explanation": r.explanation_json,
            "tier": (r.explanation_json or {}).get("tier"), "updated_at": r.updated_at,
            "asset": asset_info(a) if a else None, "also_linked_to": also or []}


def _product_brief(p: Product, variants: list[Variant]) -> dict[str, Any]:
    live = [v for v in variants if v.remote_state == "present"]
    return {"id": p.id, "title": p.title, "vendor": p.vendor, "status": p.status, "handle": p.handle,
            "image_url": (p.metadata_json or {}).get("featured_image_url"),
            "skus": [v.sku for v in live if v.sku], "variants": [{"id": v.id, "title": v.title, "sku": v.sku} for v in live]}


# ------------------------------------------------------------------ run / stats / queue

@router.post("/suggest")
def suggest(body: SuggestRequest | None = None, db: Session = Depends(get_db),
            config: AppConfig = Depends(get_config)) -> dict:
    """Synchronous; fast thanks to the token index. Moves to the job engine in Phase 6."""
    body = body or SuggestRequest()
    return matcher.suggest(db, config.matching, body.product_ids, body.include_confirmed, actor_type="user")


@router.get("/stats")
def stats(db: Session = Depends(get_db), config: AppConfig = Depends(get_config)) -> dict:
    ids = list(db.scalars(select(Product.id).where(Product.remote_state == "present")))
    by_status: dict[str, int] = {}
    for st in matcher.match_statuses(db, ids, config.matching).values():
        by_status[st] = by_status.get(st, 0) + 1
    links = {k: n for k, n in db.execute(select(ProductAsset.status, func.count(ProductAsset.id)).group_by(ProductAsset.status))}
    return {"products": len(ids), "by_match_status": by_status, "links": links,
            "auto_confirm_enabled": config.matching.auto_confirm_enabled,
            "thresholds": {"high": config.matching.high_threshold, "review": config.matching.review_threshold,
                           "low": config.matching.low_threshold}}


@router.get("/vision/status")
def vision_status(request: Request, db: Session = Depends(get_db), config: AppConfig = Depends(get_config)) -> dict:
    """Is visual matching configured and usable, and how much evidence exists so far."""
    v = config.matching.vision
    count = lambda col, *w: db.scalar(select(func.count()).select_from(col).where(*w)) or 0  # noqa: E731
    out: dict[str, Any] = {
        "enabled": v.enabled, "model": v.model, "image_allowed_hosts": v.image_allowed_hosts,
        "thumbnails": {st: count(AssetThumbnail, AssetThumbnail.status == st) for st in ("ok", "failed", "unsupported")},
        "product_images": {st: count(ProductImage, ProductImage.status == st) for st in ("ok", "failed", "rejected")},
        "asset_captions": count(VisualDescription, VisualDescription.kind == "asset"),
        "product_captions": count(VisualDescription, VisualDescription.kind == "product"),
        "verdicts": {k: count(VisionVerdict, VisionVerdict.same_object == k) for k in ("yes", "no", "unsure")},
        "weights": config.matching.weights.model_dump(),
    }
    problems = []
    if not v.enabled or not v.model:
        problems.append("Set matching.vision.enabled and matching.vision.model (a vision-capable Ollama model).")
    else:
        try:
            st = request.app.state.agent_runtime.ollama().status(v.model)
            out["ollama"] = st
            if not st.get("reachable", True):
                problems.append("Ollama is not reachable.")
            elif st.get("model_installed") is False:
                problems.append(f"The model {v.model} is not installed in Ollama.")
        except Exception as exc:  # noqa: BLE001 - status page must not fail because Ollama is down
            problems.append(f"Could not check Ollama: {exc}")
    out["ready"] = not problems
    out["problems"] = problems
    return out


@router.get("/assets/{asset_id}/thumbnail")
def asset_thumbnail(asset_id: int, request: Request, db: Session = Depends(get_db), config: AppConfig = Depends(get_config)) -> Response:
    a = db.get(Asset, asset_id)
    row = db.get(AssetThumbnail, a.sha256) if a is not None and a.sha256 else None
    if row is None or row.status != "ok" or not row.path:
        raise NotFoundError("no thumbnail for this file yet")
    # A thumbnail belongs to a file's content hash, so it never changes for the same hash: the browser keeps it and asks only with the hash (D61).
    etag = f'"{a.sha256}"'
    headers = {"Cache-Control": "private, max-age=86400", "ETag": etag}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    f = (vimages.thumb_dir(config) / row.path)
    if not f.is_file():
        raise NotFoundError("thumbnail file is missing")
    return Response(f.read_bytes(), media_type="image/png", headers=headers)


@router.get("/products/{product_id}/image")
def product_image(product_id: int, db: Session = Depends(get_db), config: AppConfig = Depends(get_config)) -> Response:
    row = db.get(ProductImage, product_id)
    if row is None or row.status != "ok" or not row.path:
        raise NotFoundError("no downloaded image for this product")
    f = vimages.product_image_dir(config) / row.path
    if not f.is_file():
        raise NotFoundError("image file is missing")
    return Response(f.read_bytes(), media_type=row.content_type or "image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


@router.get("")
def queue(tier: Literal["any", "high", "review", "low"] = "any", q: str | None = None, path: str | None = None,
          page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
          db: Session = Depends(get_db), config: AppConfig = Depends(get_config)) -> dict:
    """Review queue: products with open suggestions, grouped, best candidate first."""
    lo, hi = TIER_RANGES[tier]
    lo = max(lo, config.matching.low_threshold)
    # Optional folder filter: only suggestions whose file path contains the text (any case, / or \\ alike).
    needle = (path or "").strip().replace("\\", "/").lower()
    path_hit = func.lower(func.replace(Asset.virtual_path, "\\", "/")).contains(needle, autoescape=True) if needle else None
    best_stmt = (select(ProductAsset.product_id.label("pid"), func.max(ProductAsset.match_score).label("best"))
                 .where(ProductAsset.status == "suggested"))
    if path_hit is not None:
        best_stmt = best_stmt.join(Asset, Asset.id == ProductAsset.asset_id).where(path_hit)
    best = best_stmt.group_by(ProductAsset.product_id).subquery()
    stmt = select(Product, best.c.best).join(best, best.c.pid == Product.id).where(best.c.best >= lo, best.c.best < hi)
    if q:
        stmt = stmt.where(Product.title.icontains(q, autoescape=True))
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.execute(stmt.order_by(best.c.best.desc(), Product.title).limit(page_size).offset((page - 1) * page_size)).all()
    pids = [p.id for p, _ in rows]
    variants: dict[int, list[Variant]] = {i: [] for i in pids}
    cands: dict[int, list[ProductAsset]] = {i: [] for i in pids}
    if pids:
        for v in db.scalars(select(Variant).where(Variant.product_id.in_(pids)).order_by(Variant.position)):
            variants[v.product_id].append(v)
        cand_stmt = select(ProductAsset).where(ProductAsset.product_id.in_(pids), ProductAsset.status == "suggested")
        if path_hit is not None:
            cand_stmt = cand_stmt.join(Asset, Asset.id == ProductAsset.asset_id).where(path_hit)
        for r in db.scalars(cand_stmt.order_by(ProductAsset.match_score.desc(), ProductAsset.id)):
            cands[r.product_id].append(r)
    asset_ids = {r.asset_id for rs in cands.values() for r in rs}
    assets = {a.id: a for a in db.scalars(select(Asset).where(Asset.id.in_(asset_ids)))} if asset_ids else {}
    also: dict[int, list[str]] = {}
    if asset_ids:
        for aid, title in db.execute(select(ProductAsset.asset_id, Product.title).join(Product, Product.id == ProductAsset.product_id)
                                     .where(ProductAsset.asset_id.in_(asset_ids), ProductAsset.status == "confirmed")):
            also.setdefault(aid, []).append(title)
    return {"total": total, "page": page, "page_size": page_size, "items": [
        {"product": _product_brief(p, variants[p.id]), "best_score": b,
         "candidates": [link_dict(r, assets.get(r.asset_id), [t for t in also.get(r.asset_id, []) if t != p.title])
                        for r in cands[p.id]]} for p, b in rows]}


# ------------------------------------------------------------------ decisions

@router.post("/link", status_code=201)
def link(body: LinkRequest, db: Session = Depends(get_db)) -> dict:
    row = confirmation.link_manual(db, body.product_id, body.asset_id, body.relationship_type, body.variant_id)
    return link_dict(row, db.get(Asset, row.asset_id))


@router.get("/products/{product_id}")
def product_links(product_id: int, db: Session = Depends(get_db), config: AppConfig = Depends(get_config)) -> dict:
    p = db.get(Product, product_id)
    if p is None:
        raise NotFoundError("Product not found")
    rows = list(db.scalars(select(ProductAsset).where(ProductAsset.product_id == product_id)
                           .order_by(ProductAsset.status, ProductAsset.match_score.desc())))
    assets = {a.id: a for a in db.scalars(select(Asset).where(Asset.id.in_([r.asset_id for r in rows])))} if rows else {}
    state = db.get(ProductMatchState, product_id)
    return {"product_id": product_id, "match_status": matcher.match_statuses(db, [product_id], config.matching)[product_id],
            "flag": state.flag if state else None, "note": state.note if state else None,
            "links": [link_dict(r, assets.get(r.asset_id)) for r in rows]}


@router.put("/products/{product_id}/flag")
def put_flag(product_id: int, body: FlagRequest, db: Session = Depends(get_db)) -> dict:
    st = confirmation.set_flag(db, product_id, body.flag, body.note)
    return {"product_id": product_id, "flag": st.flag, "note": st.note}


@router.delete("/products/{product_id}/flag")
def delete_flag(product_id: int, db: Session = Depends(get_db)) -> dict:
    confirmation.clear_flag(db, product_id)
    return {"product_id": product_id, "flag": None}


@router.post("/{link_id}/confirm")
def confirm(link_id: int, body: ConfirmRequest | None = None, db: Session = Depends(get_db)) -> dict:
    row = confirmation.confirm(db, link_id, relationship_type=body.relationship_type if body else None)
    return link_dict(row, db.get(Asset, row.asset_id))


@router.post("/{link_id}/reject")
def reject(link_id: int, db: Session = Depends(get_db)) -> dict:
    row = confirmation.reject(db, link_id)
    return link_dict(row, db.get(Asset, row.asset_id))


@router.post("/{link_id}/remove")
def remove(link_id: int, db: Session = Depends(get_db)) -> dict:
    row = confirmation.remove(db, link_id)
    return link_dict(row, db.get(Asset, row.asset_id))
