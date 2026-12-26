"""Consumables (D73): a separate list from Parts for things that wear out or get used up (nozzles, build plates, PTFE tubes, glue, filters).
Purchase options and the owner's stock count work like a part's; a consumable also has a category and an optional lifetime in print hours.
Cost per print hour is shown for information; it is not part of the production cost yet."""
from __future__ import annotations

from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, BeforeValidator, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.dependencies import get_config, get_db
from app.core.config import AppConfig
from app.core.exceptions import InvalidOperationError, NotFoundError
from app.models.audit_log import record_audit
from app.models.consumables import Consumable, ConsumableOption
from app.services.consumables import service as ps
from app.services.production.service import jsonable

router = APIRouter(tags=["consumables"])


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
Url = Field(None, max_length=1000, pattern=r"^https?://")


class OptionIn(BaseModel):
    label: str | None = Field(None, max_length=200)
    quantity: int = Field(ge=1, le=1_000_000, description="how many units come in this purchase option")
    total_cost: Money = Field(description="what the whole option costs; per unit = total_cost / quantity")
    currency: str | None = Field(None, pattern=r"^[A-Za-z]{3}$")
    url: str | None = Url
    is_selected: bool = True

    @field_validator("total_cost")
    @classmethod
    def _need(cls, v):
        if v is None:
            raise ValueError("total_cost is required")
        return v


class OptionPatch(BaseModel):
    label: str | None = Field(None, max_length=200)
    quantity: int | None = Field(None, ge=1, le=1_000_000)
    total_cost: Money = None
    currency: str | None = Field(None, pattern=r"^[A-Za-z]{3}$")
    url: str | None = Url
    is_selected: bool | None = None


class ConsumableIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    category: str | None = Field(None, max_length=60, description="e.g. nozzle, build plate, PTFE tube, adhesive")
    lifetime_print_hours: float | None = Field(None, gt=0, le=1_000_000, description="how many print hours one unit lasts, if you know")
    url: str | None = Url
    image_url: str | None = Url
    notes: str | None = Field(None, max_length=4000)
    stock: int = Field(0, ge=0, le=10_000_000, description="how many you have now (the opening count)")
    options: list[OptionIn] = Field(default_factory=list, max_length=20)


class ConsumablePatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=200)
    category: str | None = Field(None, max_length=60)
    lifetime_print_hours: float | None = Field(None, gt=0, le=1_000_000)
    url: str | None = Url
    image_url: str | None = Url
    notes: str | None = Field(None, max_length=4000)
    is_active: bool | None = None


class StockIn(BaseModel):
    count: int | None = Field(None, ge=0, le=10_000_000, description="set the stock to exactly this")
    delta: int | None = Field(None, ge=-10_000_000, le=10_000_000, description="add (or take away, if negative) this many")
    note: str | None = Field(None, max_length=500)

def _cons(db: Session, pid: int) -> Consumable:
    p = db.get(Consumable, pid)
    if p is None:
        raise NotFoundError("consumable not found")
    return p


def _option(db: Session, oid: int) -> ConsumableOption:
    o = db.get(ConsumableOption, oid)
    if o is None:
        raise NotFoundError("purchase option not found")
    return o


# ------------------------------------------------------------------ consumables

@router.get("/api/consumables")
def list_consumables(include_inactive: bool = False, db: Session = Depends(get_db)) -> dict:
    q = select(Consumable).order_by(Consumable.name)
    if not include_inactive:
        q = q.where(Consumable.is_active.is_(True))
    return jsonable({"items": [ps.consumable_dict(db, p) for p in db.scalars(q)]})


@router.post("/api/consumables", status_code=201)
def add_cons(body: ConsumableIn, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict:
    c = Consumable(name=body.name, category=body.category, lifetime_print_hours=body.lifetime_print_hours, url=body.url, image_url=body.image_url,
                   notes=body.notes)
    db.add(c)
    db.flush()
    for o in body.options:
        db.add(ConsumableOption(consumable_id=c.id, label=o.label, quantity=o.quantity, total_cost=o.total_cost,
                          currency=(o.currency or cfg.production.currency).upper(), url=o.url, is_selected=o.is_selected))
    ps.initial_stock(db, c.id, body.stock)
    record_audit(db, actor_type="user", action="consumable.create", resource_type="consumable", resource_id=c.id)
    db.commit()
    return jsonable(ps.consumable_dict(db, c, detail=True))


@router.get("/api/consumables/{pid}")
def get_cons(pid: int, db: Session = Depends(get_db)) -> dict:
    return jsonable(ps.consumable_dict(db, _cons(db, pid), detail=True))


@router.put("/api/consumables/{pid}")
def edit_cons(pid: int, body: ConsumablePatch, db: Session = Depends(get_db)) -> dict:
    p = _cons(db, pid)
    data = body.model_dump(exclude_unset=True)
    for k, v in data.items():
        setattr(p, k, v)
    record_audit(db, actor_type="user", action="consumable.update", resource_type="consumable", resource_id=p.id, operation={k: str(v) for k, v in data.items()})
    db.commit()
    return jsonable(ps.consumable_dict(db, p, detail=True))


@router.delete("/api/consumables/{pid}")
def retire_cons(pid: int, db: Session = Depends(get_db)) -> dict:
    p = _cons(db, pid)
    p.is_active = False
    record_audit(db, actor_type="user", action="consumable.deactivate", resource_type="consumable", resource_id=p.id)
    db.commit()
    return {"ok": True, "note": "Marked inactive; its stock history is kept."}


@router.post("/api/consumables/{pid}/options", status_code=201)
def add_option(pid: int, body: OptionIn, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict:
    _cons(db, pid)
    o = ConsumableOption(consumable_id=pid, label=body.label, quantity=body.quantity, total_cost=body.total_cost,
                   currency=(body.currency or cfg.production.currency).upper(), url=body.url, is_selected=body.is_selected)
    db.add(o)
    db.flush()
    record_audit(db, actor_type="user", action="consumable.option_add", resource_type="consumable", resource_id=pid, operation={"option_id": o.id})
    db.commit()
    return jsonable(ps.consumable_dict(db, _cons(db, pid), detail=True))


@router.put("/api/consumables/options/{oid}")
def edit_option(oid: int, body: OptionPatch, db: Session = Depends(get_db)) -> dict:
    o = _option(db, oid)
    data = body.model_dump(exclude_unset=True)
    if "total_cost" in data and data["total_cost"] is None:
        raise InvalidOperationError("total_cost cannot be empty")
    if "quantity" in data and data["quantity"] is None:
        raise InvalidOperationError("quantity cannot be empty")
    if "currency" in data and data["currency"]:
        data["currency"] = data["currency"].upper()
    for k, v in data.items():
        setattr(o, k, v)
    record_audit(db, actor_type="user", action="consumable.option_update", resource_type="consumable", resource_id=o.consumable_id,
                 operation={"option_id": o.id, **{k: str(v) for k, v in data.items()}})
    db.commit()
    return jsonable(ps.consumable_dict(db, _cons(db, o.consumable_id), detail=True))


@router.delete("/api/consumables/options/{oid}")
def delete_option(oid: int, db: Session = Depends(get_db)) -> dict:
    o = _option(db, oid)
    pid = o.consumable_id
    db.delete(o)
    record_audit(db, actor_type="user", action="consumable.option_delete", resource_type="consumable", resource_id=pid, operation={"option_id": oid})
    db.commit()
    return jsonable(ps.consumable_dict(db, _cons(db, pid), detail=True))


@router.post("/api/consumables/{pid}/stock")
def change_stock(pid: int, body: StockIn, db: Session = Depends(get_db)) -> dict:
    """The owner's own count: give `count` (set to exactly this) or `delta` (add or remove). Each change is a new ledger line."""
    _cons(db, pid)
    if (body.count is None) == (body.delta is None):
        raise InvalidOperationError("give either count or delta, not both")
    if body.count is not None:
        ps.set_stock(db, pid, body.count, body.note)
    else:
        ps.adjust_stock(db, pid, body.delta, body.note)
    record_audit(db, actor_type="user", action="consumable.stock", resource_type="consumable", resource_id=pid,
                 operation={"count": body.count, "delta": body.delta})
    db.commit()
    return jsonable(ps.consumable_dict(db, _cons(db, pid), detail=True))


