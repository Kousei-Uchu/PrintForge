"""Consumables (D73): unit cost from purchase options, the stock ledger, and cost per print hour. Reuses the parts cost rule (the dearest ticked
option wins; unknown is never zero). Cost per print hour is shown for information only: it is NOT added to the production cost, which still
uses the consumables rate in Settings."""
from __future__ import annotations

from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.exceptions import InvalidOperationError, NotFoundError
from app.models.consumables import Consumable, ConsumableOption, ConsumableStockEntry
from app.services.parts.service import option_per_unit, part_unit_cost

SIX = Decimal("0.000001")


def stock_of(s: Session, cid: int) -> int:
    return int(s.scalar(select(func.coalesce(func.sum(ConsumableStockEntry.delta), 0)).where(ConsumableStockEntry.consumable_id == cid)) or 0)


def options_of(s: Session, cid: int) -> list[ConsumableOption]:
    return list(s.scalars(select(ConsumableOption).where(ConsumableOption.consumable_id == cid).order_by(ConsumableOption.id)))


def option_dict(o: ConsumableOption) -> dict[str, Any]:
    return {"id": o.id, "consumable_id": o.consumable_id, "label": o.label, "quantity": o.quantity, "total_cost": o.total_cost, "currency": o.currency,
            "url": o.url, "is_selected": o.is_selected, "per_unit": option_per_unit(o)}


def consumable_dict(s: Session, c: Consumable, detail: bool = False) -> dict[str, Any]:
    opts = options_of(s, c.id)
    uc = part_unit_cost(opts)       # works on any rows with quantity / total_cost / currency / is_selected
    per_hour = None
    if uc["unit_cost"] is not None and c.lifetime_print_hours and c.lifetime_print_hours > 0:
        per_hour = (uc["unit_cost"] / Decimal(str(c.lifetime_print_hours))).quantize(SIX)
    d = {"id": c.id, "name": c.name, "category": c.category, "url": c.url, "image_url": c.image_url, "notes": c.notes, "is_active": c.is_active,
         "lifetime_print_hours": c.lifetime_print_hours, "stock": stock_of(s, c.id), "unit_cost": uc["unit_cost"], "unit_cost_currency": uc["currency"],
         "unit_cost_option_id": uc["option_id"], "unit_cost_note": uc["reason"], "cost_per_print_hour": per_hour,
         "options": [option_dict(o) for o in opts], "created_at": c.created_at, "updated_at": c.updated_at}
    if detail:
        d["ledger"] = [{"id": e.id, "delta": e.delta, "reason": e.reason, "note": e.note, "created_at": e.created_at}
                       for e in s.scalars(select(ConsumableStockEntry).where(ConsumableStockEntry.consumable_id == c.id)
                                          .order_by(ConsumableStockEntry.id.desc()).limit(100))]
    return d


def _entry(s: Session, cid: int, delta: int, reason: str, note: str | None = None) -> ConsumableStockEntry:
    if s.get(Consumable, cid) is None:
        raise NotFoundError("consumable not found")
    e = ConsumableStockEntry(consumable_id=cid, delta=delta, reason=reason, note=note)
    s.add(e)
    s.flush()
    return e


def initial_stock(s: Session, cid: int, count: int) -> ConsumableStockEntry | None:
    if count < 0:
        raise InvalidOperationError("stock cannot be negative")
    return _entry(s, cid, count, "initial") if count else None


def set_stock(s: Session, cid: int, count: int, note: str | None = None) -> ConsumableStockEntry | None:
    if count < 0:
        raise InvalidOperationError("stock cannot be negative")
    if s.get(Consumable, cid) is None:
        raise NotFoundError("consumable not found")
    diff = count - stock_of(s, cid)
    return _entry(s, cid, diff, "set", note) if diff else None


def adjust_stock(s: Session, cid: int, delta: int, note: str | None = None) -> ConsumableStockEntry:
    if delta == 0:
        raise InvalidOperationError("an adjustment of zero changes nothing")
    if s.get(Consumable, cid) is None:
        raise NotFoundError("consumable not found")
    if stock_of(s, cid) + delta < 0:
        raise InvalidOperationError("that would take stock below zero")
    return _entry(s, cid, delta, "adjust", note)
