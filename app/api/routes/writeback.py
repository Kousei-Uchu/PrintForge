"""Shopify write-back API (spec 7.5). Every state-changing call here is a deliberate user action and is audited."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.dependencies import get_config, get_db
from app.core.config import AppConfig
from app.core.exceptions import NotFoundError
from app.models.writeback import ShopifyMetafieldState, ShopifyWritebackRun
from app.services.shopify import writeback as wb
from app.services.shopify.client import ShopifyError

router = APIRouter(prefix="/api/shopify/writeback", tags=["shopify-writeback"])


class EnableBody(BaseModel):
    confirm: str = Field(..., description=f"must be exactly: {wb.CONFIRM_PHRASE}")


class PlanBody(BaseModel):
    product_ids: list[int] = Field(default_factory=list, max_length=2000)
    limit: int = Field(500, ge=1, le=2000)


def _run(r: ShopifyWritebackRun, items: bool = False, offset: int = 0, limit: int = 100, cfg: AppConfig | None = None) -> dict[str, Any]:
    all_items = (r.plan_json or {}).get("items", [])
    d = {"id": r.id, "status": r.status, "summary": r.summary_json, "shop": r.shop, "api_version": r.api_version,
         "created_by": r.created_by, "approved_by": r.approved_by, "approved_at": r.approved_at, "job_id": r.job_id,
         "error": r.error_text, "created_at": r.created_at, "started_at": r.started_at, "finished_at": r.finished_at,
         "stale": bool(cfg and r.status == "planned" and wb.plan_is_stale(r, cfg))}
    if items:
        d["items_total"] = len(all_items)
        d["items"] = all_items[offset:offset + limit]
    return d


@router.get("/status")
def status(config: AppConfig = Depends(get_config), db: Session = Depends(get_db)) -> dict:
    ok, why = wb.writes_allowed(config, db)
    appr = wb.approval_state(db)
    last = db.scalars(select(ShopifyWritebackRun).order_by(ShopifyWritebackRun.id.desc()).limit(1)).first()
    if last is not None:
        wb.reconcile_run(db, last)
        db.commit()
    return {"operator_enabled": config.shopify.write_back_enabled, "user_approved": bool(appr.get("enabled")),
            "approved_by": appr.get("approved_by"), "approved_at": appr.get("approved_at"),
            "writes_allowed": ok, "why_not": why, "confirm_phrase": wb.CONFIRM_PHRASE, "namespace": wb.NAMESPACE,
            "required_scope": "write_products (plus read_products); only the forge namespace is written",
            "slicer_numbers_confirmed": config.production.slicer_mapping_confirmed,
            "fields": [{"key": f.key, "name": f.name, "type": f.type, "description": f.description} for f in wb.FIELDS],
            "tracked_values": db.scalar(select(func.count(ShopifyMetafieldState.id))) or 0,
            "latest_run": _run(last, cfg=config) if last else None}


@router.post("/enable")
def enable(body: EnableBody, config: AppConfig = Depends(get_config), db: Session = Depends(get_db)) -> dict:
    wb.enable(config, db, body.confirm)
    db.commit()
    return status(config, db)


@router.post("/disable")
def disable(config: AppConfig = Depends(get_config), db: Session = Depends(get_db)) -> dict:
    wb.disable(db)
    db.commit()
    return status(config, db)


@router.get("/definitions")
def definitions(request: Request, config: AppConfig = Depends(get_config)) -> dict:
    """Live, read-only check of the forge.* metafield definitions in Shopify."""
    try:
        with wb.open_client(request.app.state.sync_manager, config) as client:
            return {"ok": True, "definitions": wb.check_definitions(client)}
    except ShopifyError as exc:
        return {"ok": False, "error": str(exc), "error_type": type(exc).__name__}


@router.post("/definitions")
def create_definitions(request: Request, config: AppConfig = Depends(get_config), db: Session = Depends(get_db)) -> dict:
    """Create the missing typed definitions. Needs write-back to be enabled; never alters existing definitions."""
    try:
        with wb.open_client(request.app.state.sync_manager, config) as client:
            return {"ok": True, "results": wb.ensure_definitions(db, config, client, actor_type="user")}
    except ShopifyError as exc:
        return {"ok": False, "error": str(exc), "error_type": type(exc).__name__}


@router.post("/plan", status_code=201)
def plan(body: PlanBody | None = None, config: AppConfig = Depends(get_config), db: Session = Depends(get_db)) -> dict:
    """Preview what would be written. Local data only; allowed while write-back is off."""
    b = body or PlanBody()
    run = wb.create_plan(db, config, b.product_ids or None, limit=b.limit)
    db.commit()
    return _run(run, items=True, cfg=config)


@router.get("/runs")
def runs(limit: int = Query(20, ge=1, le=100), config: AppConfig = Depends(get_config), db: Session = Depends(get_db)) -> dict:
    rows = db.scalars(select(ShopifyWritebackRun).order_by(ShopifyWritebackRun.id.desc()).limit(limit)).all()
    for r in rows:
        wb.reconcile_run(db, r)
    db.commit()
    return {"items": [_run(r, cfg=config) for r in rows]}


@router.get("/runs/{run_id}")
def get_run(run_id: int, offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=500),
            config: AppConfig = Depends(get_config), db: Session = Depends(get_db)) -> dict:
    r = db.get(ShopifyWritebackRun, run_id)
    if r is None:
        raise NotFoundError("write-back run not found")
    wb.reconcile_run(db, r)
    db.commit()
    return _run(r, items=True, offset=offset, limit=limit, cfg=config)


@router.post("/runs/{run_id}/apply", status_code=202)
def apply(run_id: int, request: Request, config: AppConfig = Depends(get_config), db: Session = Depends(get_db)) -> dict:
    """The user's approval of this exact plan: starts the background job that writes to Shopify."""
    db.close()
    job_id = wb.start_run(request.app.state.job_engine, request.app.state.session_factory, config, run_id,
                          approved_by="user", actor_type="user", origin="user")
    return {"run_id": run_id, "job_id": job_id, "status": "queued"}


@router.post("/runs/{run_id}/cancel")
def cancel(run_id: int, request: Request, config: AppConfig = Depends(get_config), db: Session = Depends(get_db)) -> dict:
    r = db.get(ShopifyWritebackRun, run_id)
    if r is None:
        raise NotFoundError("write-back run not found")
    if r.status == "planned":
        r.status = "cancelled"
        db.commit()
    elif r.status in ("queued", "running") and r.job_id:
        request.app.state.job_engine.cancel(r.job_id, reason="cancelled by user", actor="user")
        db.refresh(r)
    else:
        raise HTTPException(409, f"run is {r.status}; nothing to cancel")
    return _run(r, cfg=config)
