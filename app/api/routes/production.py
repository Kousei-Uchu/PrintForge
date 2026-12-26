from __future__ import annotations

import json
import re
from datetime import datetime
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from pydantic import BaseModel, BeforeValidator, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.dependencies import get_config, get_db
from app.core.config import AppConfig, PowerEntry, ProductionConfig
from app.core.exceptions import InvalidOperationError, NotFoundError
from app.models.audit_log import record_audit
from app.models.production import PrintStatistics, Printer
from app.models.slicing import SlicerProfile
from app.services.production import service as svc
from app.services.production.costs import resolve_power
from app.services.production.statistics import backfill
from app.services.telemetry.printer_telemetry import sync_printer, sync_all_printers, discover_printers, bambu_login, bambu_verify_code, bambu_list_devices, get_printer_status, get_all_printer_statuses

router = APIRouter(tags=["production"])


def _money(v):
    if v is None or v == "":
        return None
    try:
        d = Decimal(str(v))
    except Exception as exc:
        raise ValueError("must be a decimal number") from exc
    if not d.is_finite() or d < 0:
        raise ValueError("must be a non-negative number")
    return d


Money = Annotated[Decimal | None, BeforeValidator(_money)]
Cur = Annotated[str, Field(pattern=r"^[A-Za-z]{3}$")]


class PrinterIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    manufacturer: str | None = None
    model: str | None = None
    variant: str | None = None
    nozzle_diameter_mm: float | None = Field(None, gt=0, le=5)
    build_volume_x: float | None = Field(None, gt=0)
    build_volume_y: float | None = Field(None, gt=0)
    build_volume_z: float | None = Field(None, gt=0)
    slicer_backend: str | None = None
    slicer_profile_id: int | None = None
    average_power_w: float | None = Field(None, gt=0, le=10000)
    purchase_price: Money = None
    lifetime_operating_hours: float | None = Field(None, gt=0)
    maintenance_per_hour: Money = None
    currency: Cur = "AUD"
    notes: str | None = None
    connection_type: str | None = Field(None, pattern=r"^(moonraker|bambu_cloud|bambu_lan)$")
    connection_url: str | None = Field(None, max_length=500)
    connection_config_json: dict | None = None
    total_print_seconds: float | None = Field(None, ge=0)
    telemetry_last_synced_at: datetime | None = None
    telemetry_last_error: str | None = None
    is_active: bool = True

    @field_validator("currency")
    @classmethod
    def _up(cls, v: str) -> str:
        return v.upper()


class PrinterPatch(PrinterIn):
    name: str | None = Field(None, min_length=1, max_length=200)  # type: ignore[assignment]
    currency: Cur | None = None  # type: ignore[assignment]
    is_active: bool | None = None  # type: ignore[assignment]


def _check_profile(db: Session, pid: int | None) -> None:
    if pid is not None and db.get(SlicerProfile, pid) is None:
        raise NotFoundError("slicer profile not found")


def _apply(row, data: dict) -> None:
    for k, v in data.items():
        setattr(row, k, v)


# ------------------------------------------------------------------ printers

@router.get("/api/printers")
def list_printers(include_inactive: bool = False, db: Session = Depends(get_db)) -> dict:
    q = select(Printer).order_by(Printer.name)
    if not include_inactive:
        q = q.where(Printer.is_active.is_(True))
    return svc.jsonable({"items": [svc.printer_dict(p) for p in db.scalars(q)]})


@router.post("/api/printers", status_code=201)
def add_printer(body: PrinterIn, db: Session = Depends(get_db)) -> dict:
    if db.scalar(select(Printer.id).where(Printer.name == body.name)):
        raise InvalidOperationError("a printer with that name already exists")
    _check_profile(db, body.slicer_profile_id)
    p = Printer(**body.model_dump())
    db.add(p)
    db.flush()
    record_audit(db, actor_type="user", action="printer.create", resource_type="printer", resource_id=p.id)
    db.commit()
    return svc.jsonable(svc.printer_dict(p))


@router.put("/api/printers/{pid}")
def edit_printer(pid: int, body: PrinterPatch, db: Session = Depends(get_db)) -> dict:
    p = db.get(Printer, pid)
    if p is None:
        raise NotFoundError("printer not found")
    data = body.model_dump(exclude_unset=True)
    if "name" in data and data["name"] != p.name and db.scalar(select(Printer.id).where(Printer.name == data["name"])):
        raise InvalidOperationError("a printer with that name already exists")
    _check_profile(db, data.get("slicer_profile_id"))
    _apply(p, data)
    record_audit(db, actor_type="user", action="printer.update", resource_type="printer", resource_id=p.id,
                 operation={k: str(v) for k, v in data.items()})
    db.commit()
    return svc.jsonable(svc.printer_dict(p))


@router.delete("/api/printers/{pid}")
def retire_printer(pid: int, db: Session = Depends(get_db)) -> dict:
    p = db.get(Printer, pid)
    if p is None:
        raise NotFoundError("printer not found")
    p.is_active = False  # never deleted: historical statistics refer to it
    record_audit(db, actor_type="user", action="printer.deactivate", resource_type="printer", resource_id=p.id)
    db.commit()
    return {"ok": True, "note": "Marked inactive; history is kept."}


@router.post("/api/printers/{pid}/sync-telemetry")
def sync_printer_telemetry(pid: int, db: Session = Depends(get_db)) -> dict:
    p = db.get(Printer, pid)
    if p is None:
        raise NotFoundError("printer not found")
    result = sync_printer(db, p)
    db.commit()
    return svc.jsonable(result)


@router.post("/api/printers/sync-telemetry")
def sync_all_printer_telemetry(db: Session = Depends(get_db)) -> dict:
    result = sync_all_printers(db)
    db.commit()
    return svc.jsonable(result)


@router.post("/api/printers/discover")
def discover_printers_on_network(db: Session = Depends(get_db)) -> dict:
    return svc.jsonable(discover_printers(db))


@router.get("/api/printers/status")
def printers_status(db: Session = Depends(get_db)) -> dict:
    return svc.jsonable(get_all_printer_statuses(db))


@router.get("/api/printers/{pid}/status")
def printer_status(pid: int, db: Session = Depends(get_db)) -> dict:
    p = db.get(Printer, pid)
    if p is None:
        raise NotFoundError("printer not found")
    return svc.jsonable(get_printer_status(p))


class BambuLoginIn(BaseModel):
    email: str
    password: str = ""


class BambuVerifyIn(BaseModel):
    email: str
    code: str


class BambuDevicesIn(BaseModel):
    access_token: str


@router.post("/api/printers/bambu/login")
def bambu_cloud_login(body: BambuLoginIn) -> dict:
    return svc.jsonable(bambu_login(body.email, body.password))


@router.post("/api/printers/bambu/verify")
def bambu_cloud_verify(body: BambuVerifyIn) -> dict:
    return svc.jsonable(bambu_verify_code(body.email, body.code))


@router.post("/api/printers/bambu/devices")
def bambu_cloud_devices(body: BambuDevicesIn) -> dict:
    return {"items": svc.jsonable(bambu_list_devices(body.access_token))}


# ------------------------------------------------------------------ power table preview

class PowerPreviewIn(BaseModel):
    power_mode: str = Field("watts", pattern=r"^(watts|percent)$")
    power_hard_w: float = Field(200.0, ge=0)
    power_percent: float = Field(0.08, ge=0, le=1)
    power_table: list[PowerEntry] | None = None


@router.post("/api/production/power-preview")
def power_preview(body: PowerPreviewIn, config: AppConfig = Depends(get_config)) -> dict:
    """What the slider and table currently resolve to, by the same function the cost calculation uses (nothing is saved)."""
    cur = config.production.model_dump()
    cur.update(power_mode=body.power_mode, power_hard_w=body.power_hard_w, power_percent=body.power_percent)
    if body.power_table is not None:
        cur["power_table"] = [e.model_dump() for e in body.power_table]
    prod = ProductionConfig(**cur)
    return {"groups": {g: resolve_power(prod, None, slicer) for g, slicer in (("bambu", "bambu_studio"), ("orca", "orcaslicer"))},
            "table": [e.model_dump() for e in prod.power_table]}


# ------------------------------------------------------------------ production

class CalcIn(BaseModel):
    statistics_id: int
    units: int = Field(1, ge=1, le=10000, description="items printed in this job; packaging scales with it")
    printer_id: int | None = None
    labour_minutes: float | None = Field(None, ge=0)


class RecommendIn(BaseModel):
    statistics_id: int
    note: str | None = Field(None, max_length=1000)


@router.get("/api/production")
def production_list(product_id: int | None = None, page: int = 1, page_size: int = 25, db: Session = Depends(get_db)) -> dict:
    return svc.jsonable(svc.list_statistics(db, product_id, page, page_size))


@router.get("/api/production/analytics")
def production_analytics(db: Session = Depends(get_db)) -> dict:
    return svc.jsonable(svc.analytics(db))


@router.get("/api/production/export")
def production_export(format: str = Query("csv", pattern="^(csv|json)$"), product_id: int | None = None,
                      db: Session = Depends(get_db)) -> Response:
    rows = svc.export_rows(db, product_id)
    if format == "json":
        return Response(json.dumps(rows, default=str, indent=2), media_type="application/json",
                        headers={"Content-Disposition": 'attachment; filename="forge-production.json"'})
    return Response(svc.export_csv(rows), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="forge-production.csv"'})


@router.post("/api/production/backfill")
def production_backfill(db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict:
    n = backfill(db, cfg.production)
    db.commit()
    return {"created": n}


@router.post("/api/production/calculate", status_code=201)
def production_calculate(body: CalcIn, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict:
    row = svc.calculate_for_statistics(db, cfg.production, body.statistics_id, units=body.units, printer_id=body.printer_id,
                                       labour_minutes=body.labour_minutes)
    db.commit()
    return svc.jsonable(svc.cost_dict(row, detail=True))


@router.get("/api/production/products/{product_id}")
def production_product(product_id: int, db: Session = Depends(get_db)) -> dict:
    return svc.jsonable(svc.product_summary(db, product_id))


@router.put("/api/production/products/{product_id}/recommendation")
def production_recommend(product_id: int, body: RecommendIn, db: Session = Depends(get_db)) -> dict:
    svc.set_recommendation(db, product_id, body.statistics_id, body.note)
    db.commit()
    return svc.jsonable(svc.product_summary(db, product_id))


@router.get("/api/production/{statistics_id}")
def production_detail(statistics_id: int, db: Session = Depends(get_db)) -> dict:
    st = db.get(PrintStatistics, statistics_id)
    if st is None:
        raise NotFoundError("statistics record not found")
    costs = db.scalars(select(svc.ProductionCost).where(svc.ProductionCost.statistics_id == statistics_id)
                       .order_by(svc.ProductionCost.id.desc())).all()
    return svc.jsonable({**svc.stats_dict(st, costs[0] if costs else None, detail=True), "cost_history": [svc.cost_dict(c) for c in costs]})
