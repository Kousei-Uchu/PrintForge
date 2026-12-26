"""Additional parts (milestone 2): parts bought elsewhere with several purchase options, a stock ledger, and per-product part slots.
Stock changes here are only the owner's own counts ('set' / 'adjust'). `consume_stock` and `restock` exist in the service for the future
"mark printed + assembled" step and are deliberately not exposed."""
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
from app.models.parts import Part, PartOption, ProductPartSlot, ProductPartSlotPart
from app.models.product import Product
from app.services.parts import service as ps
from app.services.production.service import jsonable

router = APIRouter(tags=["parts"])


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


class PartIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    url: str | None = Url
    image_url: str | None = Url
    notes: str | None = Field(None, max_length=4000)
    stock: int = Field(0, ge=0, le=10_000_000, description="how many you have now (the opening count)")
    options: list[OptionIn] = Field(default_factory=list, max_length=20)


class PartPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=200)
    url: str | None = Url
    image_url: str | None = Url
    notes: str | None = Field(None, max_length=4000)
    is_active: bool | None = None


class StockIn(BaseModel):
    count: int | None = Field(None, ge=0, le=10_000_000, description="set the stock to exactly this")
    delta: int | None = Field(None, ge=-10_000_000, le=10_000_000, description="add (or take away, if negative) this many")
    note: str | None = Field(None, max_length=500)


class SlotIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    quantity: int = Field(1, ge=1, le=1000, description="how many of the part one product uses")


class SlotPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=120)
    quantity: int | None = Field(None, ge=1, le=1000)


class SlotPartIn(BaseModel):
    part_id: int


def _part(db: Session, pid: int) -> Part:
    p = db.get(Part, pid)
    if p is None:
        raise NotFoundError("part not found")
    return p


def _option(db: Session, oid: int) -> PartOption:
    o = db.get(PartOption, oid)
    if o is None:
        raise NotFoundError("purchase option not found")
    return o


def _slot(db: Session, sid: int) -> ProductPartSlot:
    sl = db.get(ProductPartSlot, sid)
    if sl is None:
        raise NotFoundError("part slot not found")
    return sl


def _slots_payload(db: Session, product_id: int, cfg: AppConfig) -> dict:
    return jsonable(ps.product_parts_cost(db, product_id, cfg.production.currency))


# ------------------------------------------------------------------ parts

@router.get("/api/parts")
def list_parts(include_inactive: bool = False, db: Session = Depends(get_db)) -> dict:
    q = select(Part).order_by(Part.name)
    if not include_inactive:
        q = q.where(Part.is_active.is_(True))
    return jsonable({"items": [ps.part_dict(db, p) for p in db.scalars(q)]})


@router.post("/api/parts", status_code=201)
def add_part(body: PartIn, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict:
    part = Part(name=body.name, url=body.url, image_url=body.image_url, notes=body.notes)
    db.add(part)
    db.flush()
    for o in body.options:
        db.add(PartOption(part_id=part.id, label=o.label, quantity=o.quantity, total_cost=o.total_cost,
                          currency=(o.currency or cfg.production.currency).upper(), url=o.url, is_selected=o.is_selected))
    ps.initial_stock(db, part.id, body.stock)
    record_audit(db, actor_type="user", action="part.create", resource_type="part", resource_id=part.id)
    db.commit()
    return jsonable(ps.part_dict(db, part, detail=True))


@router.get("/api/parts/{pid}")
def get_part(pid: int, db: Session = Depends(get_db)) -> dict:
    return jsonable(ps.part_dict(db, _part(db, pid), detail=True))


@router.put("/api/parts/{pid}")
def edit_part(pid: int, body: PartPatch, db: Session = Depends(get_db)) -> dict:
    p = _part(db, pid)
    data = body.model_dump(exclude_unset=True)
    for k, v in data.items():
        setattr(p, k, v)
    record_audit(db, actor_type="user", action="part.update", resource_type="part", resource_id=p.id, operation={k: str(v) for k, v in data.items()})
    db.commit()
    return jsonable(ps.part_dict(db, p, detail=True))


@router.delete("/api/parts/{pid}")
def retire_part(pid: int, db: Session = Depends(get_db)) -> dict:
    p = _part(db, pid)
    p.is_active = False
    record_audit(db, actor_type="user", action="part.deactivate", resource_type="part", resource_id=p.id)
    db.commit()
    return {"ok": True, "note": "Marked inactive; its stock history and product slots are kept."}


@router.post("/api/parts/{pid}/options", status_code=201)
def add_option(pid: int, body: OptionIn, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict:
    _part(db, pid)
    o = PartOption(part_id=pid, label=body.label, quantity=body.quantity, total_cost=body.total_cost,
                   currency=(body.currency or cfg.production.currency).upper(), url=body.url, is_selected=body.is_selected)
    db.add(o)
    db.flush()
    record_audit(db, actor_type="user", action="part.option_add", resource_type="part", resource_id=pid, operation={"option_id": o.id})
    db.commit()
    return jsonable(ps.part_dict(db, _part(db, pid), detail=True))


@router.put("/api/parts/options/{oid}")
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
    record_audit(db, actor_type="user", action="part.option_update", resource_type="part", resource_id=o.part_id,
                 operation={"option_id": o.id, **{k: str(v) for k, v in data.items()}})
    db.commit()
    return jsonable(ps.part_dict(db, _part(db, o.part_id), detail=True))


@router.delete("/api/parts/options/{oid}")
def delete_option(oid: int, db: Session = Depends(get_db)) -> dict:
    o = _option(db, oid)
    pid = o.part_id
    db.delete(o)
    record_audit(db, actor_type="user", action="part.option_delete", resource_type="part", resource_id=pid, operation={"option_id": oid})
    db.commit()
    return jsonable(ps.part_dict(db, _part(db, pid), detail=True))


@router.post("/api/parts/{pid}/stock")
def change_stock(pid: int, body: StockIn, db: Session = Depends(get_db)) -> dict:
    """The owner's own count: give `count` (set to exactly this) or `delta` (add or remove). Each change is a new ledger line."""
    _part(db, pid)
    if (body.count is None) == (body.delta is None):
        raise InvalidOperationError("give either count or delta, not both")
    if body.count is not None:
        ps.set_stock(db, pid, body.count, body.note)
    else:
        ps.adjust_stock(db, pid, body.delta, body.note)
    record_audit(db, actor_type="user", action="part.stock", resource_type="part", resource_id=pid,
                 operation={"count": body.count, "delta": body.delta})
    db.commit()
    return jsonable(ps.part_dict(db, _part(db, pid), detail=True))


# ------------------------------------------------------------------ product part slots

@router.get("/api/products/{product_id}/part-slots")
def product_slots(product_id: int, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict:
    if db.get(Product, product_id) is None:
        raise NotFoundError("product not found")
    return _slots_payload(db, product_id, cfg)


@router.post("/api/products/{product_id}/part-slots", status_code=201)
def add_slot(product_id: int, body: SlotIn, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict:
    if db.get(Product, product_id) is None:
        raise NotFoundError("product not found")
    if db.scalar(select(ProductPartSlot.id).where(ProductPartSlot.product_id == product_id, ProductPartSlot.name == body.name)):
        raise InvalidOperationError(f"this product already has a part slot named '{body.name}'")
    sl = ProductPartSlot(product_id=product_id, name=body.name, quantity=body.quantity)
    db.add(sl)
    db.flush()
    record_audit(db, actor_type="user", action="part_slot.create", resource_type="product", resource_id=product_id,
                 operation={"slot": body.name, "quantity": body.quantity})
    db.commit()
    return _slots_payload(db, product_id, cfg)


@router.put("/api/part-slots/{sid}")
def edit_slot(sid: int, body: SlotPatch, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict:
    sl = _slot(db, sid)
    data = body.model_dump(exclude_unset=True)
    if data.get("name") and data["name"] != sl.name and db.scalar(
            select(ProductPartSlot.id).where(ProductPartSlot.product_id == sl.product_id, ProductPartSlot.name == data["name"])):
        raise InvalidOperationError(f"this product already has a part slot named '{data['name']}'")
    for k, v in data.items():
        if v is not None:
            setattr(sl, k, v)
    record_audit(db, actor_type="user", action="part_slot.update", resource_type="product", resource_id=sl.product_id, operation=data)
    db.commit()
    return _slots_payload(db, sl.product_id, cfg)


@router.delete("/api/part-slots/{sid}")
def delete_slot(sid: int, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict:
    sl = _slot(db, sid)
    pid = sl.product_id
    db.delete(sl)
    record_audit(db, actor_type="user", action="part_slot.delete", resource_type="product", resource_id=pid, operation={"slot_id": sid})
    db.commit()
    return _slots_payload(db, pid, cfg)


@router.post("/api/part-slots/{sid}/parts", status_code=201)
def add_slot_part(sid: int, body: SlotPartIn, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict:
    sl = _slot(db, sid)
    _part(db, body.part_id)
    if db.scalar(select(ProductPartSlotPart.id).where(ProductPartSlotPart.slot_id == sid, ProductPartSlotPart.part_id == body.part_id)):
        raise InvalidOperationError("that part is already an option for this slot")
    db.add(ProductPartSlotPart(slot_id=sid, part_id=body.part_id))
    record_audit(db, actor_type="user", action="part_slot.add_part", resource_type="product", resource_id=sl.product_id,
                 operation={"slot_id": sid, "part_id": body.part_id})
    db.commit()
    return _slots_payload(db, sl.product_id, cfg)


@router.delete("/api/part-slots/{sid}/parts/{part_id}")
def remove_slot_part(sid: int, part_id: int, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict:
    sl = _slot(db, sid)
    link = db.scalar(select(ProductPartSlotPart).where(ProductPartSlotPart.slot_id == sid, ProductPartSlotPart.part_id == part_id))
    if link is None:
        raise NotFoundError("that part is not an option for this slot")
    db.delete(link)
    record_audit(db, actor_type="user", action="part_slot.remove_part", resource_type="product", resource_id=sl.product_id,
                 operation={"slot_id": sid, "part_id": part_id})
    db.commit()
    return _slots_payload(db, sl.product_id, cfg)
