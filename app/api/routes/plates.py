"""Plate analysis: what is on a plate, how many complete sets of which product. Confirmation is a person's decision."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.dependencies import get_config, get_db, get_registry
from app.core.config import AppConfig
from app.core.exceptions import NotFoundError
from app.models.plates import PlateAnalysis
from app.services.asset_indexer.formats import FormatRegistry
from app.services.plates import service as svc

router = APIRouter(prefix="/api/plates", tags=["plates"])


class AnalyseRequest(BaseModel):
    source_kind: str = Field(..., pattern="^(slice_job|asset)$")
    source_id: int = Field(..., ge=1)
    force: bool = False


class GroupDecision(BaseModel):
    product_id: int | None = None
    asset_id: int | None = None


class ConfirmRequest(BaseModel):
    groups: dict[str, GroupDecision] = {}
    sets: dict[str, int] | None = None
    note: str | None = Field(None, max_length=1000)


class CostRequest(BaseModel):
    printer_id: int | None = None
    labour_minutes: float | None = Field(None, ge=0)
    accept_unconfirmed: bool = False


class QuantityRequest(BaseModel):
    quantity: int = Field(..., ge=1, le=1000)


def dump(r: PlateAnalysis) -> dict[str, Any]:
    return {"id": r.id, "source_kind": r.source_kind, "source_id": r.source_id, "asset_id": r.asset_id, "slice_job_id": r.slice_job_id,
            "status": r.status, "confirmed_by": r.confirmed_by, "confirmed_at": r.confirmed_at, "note": r.note, "analysis": r.analysis_json,
            "overrides": r.overrides_json}


@router.post("/analyse")
def analyse(body: AnalyseRequest, s: Session = Depends(get_db), cfg: AppConfig = Depends(get_config),
            reg: FormatRegistry = Depends(get_registry)) -> dict[str, Any]:
    row = svc.analyse_source(s, cfg, reg, body.source_kind, body.source_id, force=body.force)
    s.commit()
    return dump(row)


@router.get("")
def list_analyses(status: str | None = None, needs_review: bool | None = None, s: Session = Depends(get_db)) -> dict[str, Any]:
    q = select(PlateAnalysis).order_by(PlateAnalysis.updated_at.desc()).limit(200)
    if status:
        q = q.where(PlateAnalysis.status == status)
    rows = list(s.scalars(q))
    if needs_review is not None:
        rows = [r for r in rows if bool(r.analysis_json.get("needs_review")) == needs_review]
    return {"items": [{**{k: v for k, v in dump(r).items() if k not in ("analysis", "overrides")},
                       "needs_review": r.analysis_json.get("needs_review"), "multi_product": r.analysis_json.get("multi_product"),
                       "products": [{"product_id": p["product_id"], "sets": p.get("sets")} for p in r.analysis_json.get("products", [])]}
                      for r in rows]}


@router.get("/{analysis_id}")
def get_analysis(analysis_id: int, s: Session = Depends(get_db)) -> dict[str, Any]:
    r = s.get(PlateAnalysis, analysis_id)
    if r is None:
        raise NotFoundError("plate analysis not found")
    return dump(r)


@router.post("/{analysis_id}/confirm")
def confirm(analysis_id: int, body: ConfirmRequest, s: Session = Depends(get_db), cfg: AppConfig = Depends(get_config),
            reg: FormatRegistry = Depends(get_registry)) -> dict[str, Any]:
    row = svc.confirm(s, cfg, reg, analysis_id, {k: v.model_dump() for k, v in body.groups.items()}, body.sets, body.note)
    s.commit()
    return dump(row)


@router.post("/{analysis_id}/costs")
def costs(analysis_id: int, body: CostRequest, s: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict[str, Any]:
    out = svc.calculate_plate_costs(s, cfg, analysis_id, printer_id=body.printer_id, labour_minutes=body.labour_minutes,
                                    accept_unconfirmed=body.accept_unconfirmed)
    s.commit()
    return {"items": out}


@router.put("/links/{link_id}/quantity")
def set_quantity(link_id: int, body: QuantityRequest, s: Session = Depends(get_db)) -> dict[str, Any]:
    link = svc.set_component_quantity(s, link_id, body.quantity)
    s.commit()
    return {"id": link.id, "quantity": link.quantity}
