"""Part costs, product part slots and the stock ledger (milestone 2)."""
from __future__ import annotations

from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.exceptions import InvalidOperationError, NotFoundError
from app.models.parts import Part, PartOption, PartStockEntry, ProductPartSlot, ProductPartSlotPart

SIX = Decimal("0.000001")


def option_per_unit(o: PartOption) -> Decimal | None:
    if not o.quantity or o.quantity < 1 or o.total_cost is None:
        return None
    return (Decimal(o.total_cost) / o.quantity).quantize(SIX)


def part_unit_cost(part_options: list[PartOption], currency: str | None = None) -> dict[str, Any]:
    """Per-unit cost of a part = the HIGHEST per-unit price among its *selected* options (the conservative choice).
    Returns {unit_cost, option_id, currency, reason}; unit_cost is None, with a reason, when it cannot be worked out."""
    sel = [o for o in part_options if o.is_selected]
    none = {"unit_cost": None, "option_id": None, "currency": None}
    if not part_options:
        return {**none, "reason": "no purchase options"}
    if not sel:
        return {**none, "reason": "no purchase option is selected for costing"}
    priced = [(option_per_unit(o), o) for o in sel]
    priced = [(p, o) for p, o in priced if p is not None]
    if not priced:
        return {**none, "reason": "the selected options have no valid quantity/cost"}
    if currency and any(o.currency.upper() != currency.upper() for _, o in priced):
        return {**none, "reason": f"an option is priced in a currency other than {currency.upper()} (no conversion is done)"}
    p, o = max(priced, key=lambda t: t[0])
    return {"unit_cost": p, "option_id": o.id, "currency": o.currency, "reason": None}


def stock_of(s: Session, part_id: int) -> int:
    return int(s.scalar(select(func.coalesce(func.sum(PartStockEntry.delta), 0)).where(PartStockEntry.part_id == part_id)) or 0)


def options_of(s: Session, part_id: int) -> list[PartOption]:
    return list(s.scalars(select(PartOption).where(PartOption.part_id == part_id).order_by(PartOption.id)))


def option_dict(o: PartOption) -> dict[str, Any]:
    return {"id": o.id, "part_id": o.part_id, "label": o.label, "quantity": o.quantity, "total_cost": o.total_cost, "currency": o.currency,
            "url": o.url, "is_selected": o.is_selected, "per_unit": option_per_unit(o)}


def part_dict(s: Session, p: Part, detail: bool = False) -> dict[str, Any]:
    opts = options_of(s, p.id)
    uc = part_unit_cost(opts)
    d = {"id": p.id, "name": p.name, "url": p.url, "image_url": p.image_url, "notes": p.notes, "is_active": p.is_active,
         "stock": stock_of(s, p.id), "unit_cost": uc["unit_cost"], "unit_cost_currency": uc["currency"],
         "unit_cost_option_id": uc["option_id"], "unit_cost_note": uc["reason"],
         "options": [option_dict(o) for o in opts], "created_at": p.created_at, "updated_at": p.updated_at}
    if detail:
        d["ledger"] = [{"id": e.id, "delta": e.delta, "reason": e.reason, "variant_id": e.variant_id, "note": e.note, "created_at": e.created_at}
                       for e in s.scalars(select(PartStockEntry).where(PartStockEntry.part_id == p.id).order_by(PartStockEntry.id.desc()).limit(100))]
        d["used_in_slots"] = [{"slot_id": sl.id, "slot": sl.name, "product_id": sl.product_id}
                              for sl in s.scalars(select(ProductPartSlot).join(ProductPartSlotPart, ProductPartSlotPart.slot_id == ProductPartSlot.id)
                                                  .where(ProductPartSlotPart.part_id == p.id))]
    return d


# ---------------------------------------------------------------- stock ledger (append-only)

def _entry(s: Session, part_id: int, delta: int, reason: str, note: str | None = None, variant_id: int | None = None) -> PartStockEntry:
    if s.get(Part, part_id) is None:
        raise NotFoundError("part not found")
    e = PartStockEntry(part_id=part_id, delta=delta, reason=reason, note=note, variant_id=variant_id)
    s.add(e)
    s.flush()
    return e


def initial_stock(s: Session, part_id: int, count: int) -> PartStockEntry | None:
    """The opening count when a part is first entered."""
    if count < 0:
        raise InvalidOperationError("stock cannot be negative")
    return _entry(s, part_id, count, "initial") if count else None


def set_stock(s: Session, part_id: int, count: int, note: str | None = None) -> PartStockEntry | None:
    """Make the stock equal `count` by adding the difference to the ledger. Returns None when nothing changed."""
    if count < 0:
        raise InvalidOperationError("stock cannot be negative")
    if s.get(Part, part_id) is None:
        raise NotFoundError("part not found")
    diff = count - stock_of(s, part_id)
    return _entry(s, part_id, diff, "set", note) if diff else None


def adjust_stock(s: Session, part_id: int, delta: int, note: str | None = None) -> PartStockEntry:
    if delta == 0:
        raise InvalidOperationError("an adjustment of zero changes nothing")
    if s.get(Part, part_id) is None:
        raise NotFoundError("part not found")
    if stock_of(s, part_id) + delta < 0:
        raise InvalidOperationError("that would take stock below zero")
    return _entry(s, part_id, delta, "adjust", note)


def restock(s: Session, part_id: int, qty: int, note: str | None = None) -> PartStockEntry:
    """NOT WIRED TO ANY ROUTE YET. For the future restocking flow."""
    if qty < 1:
        raise InvalidOperationError("restock quantity must be at least 1")
    return _entry(s, part_id, qty, "restock", note)


def consume_stock(s: Session, part_id: int, qty: int, *, variant_id: int | None = None, note: str | None = None) -> PartStockEntry:
    """NOT WIRED TO ANY ROUTE YET. The future "mark variant printed + assembled" step calls this once per slot with the part the
    owner says was used. Refuses to take stock below zero."""
    if qty < 1:
        raise InvalidOperationError("consume quantity must be at least 1")
    if s.get(Part, part_id) is None:
        raise NotFoundError("part not found")
    if stock_of(s, part_id) - qty < 0:
        raise InvalidOperationError("not enough stock")
    return _entry(s, part_id, -qty, "consume", note, variant_id)


# ---------------------------------------------------------------- product part slots

def slot_parts(s: Session, slot_id: int) -> list[Part]:
    return list(s.scalars(select(Part).join(ProductPartSlotPart, ProductPartSlotPart.part_id == Part.id)
                          .where(ProductPartSlotPart.slot_id == slot_id).order_by(Part.name)))


def slot_cost(s: Session, slot: ProductPartSlot, currency: str | None = None) -> dict[str, Any]:
    """Cost of one slot per product = quantity x the highest per-unit cost among the slot's parts. A part with no usable cost
    makes the slot unknown (never counted as zero) and is named in `missing`."""
    parts, rows, missing = slot_parts(s, slot.id), [], []
    for p in parts:
        uc = part_unit_cost(options_of(s, p.id), currency)
        rows.append({"part_id": p.id, "name": p.name, "unit_cost": uc["unit_cost"], "stock": stock_of(s, p.id), "note": uc["reason"]})
        if uc["unit_cost"] is None:
            missing.append(f"slot '{slot.name}': part '{p.name}' has no usable cost ({uc['reason']})")
    priced = [r for r in rows if r["unit_cost"] is not None]
    if not parts:
        missing.append(f"slot '{slot.name}' has no parts assigned")
    top = max(priced, key=lambda r: r["unit_cost"]) if priced and not missing else None
    return {"slot_id": slot.id, "name": slot.name, "quantity": slot.quantity, "parts": rows, "priced_by": None if top is None else top["name"],
            "unit_cost": None if top is None else top["unit_cost"],
            "cost": None if top is None else (top["unit_cost"] * slot.quantity), "missing": missing}


def product_parts_cost(s: Session, product_id: int, currency: str | None = None) -> dict[str, Any]:
    """Parts cost for ONE product: the sum of its slot costs. total is None if any slot is unknown; no slots = no parts cost."""
    slots = list(s.scalars(select(ProductPartSlot).where(ProductPartSlot.product_id == product_id).order_by(ProductPartSlot.id)))
    rows = [slot_cost(s, sl, currency) for sl in slots]
    missing = [m for r in rows for m in r["missing"]]
    total = None if (not rows or any(r["cost"] is None for r in rows)) else sum((r["cost"] for r in rows), Decimal(0))
    return {"product_id": product_id, "has_slots": bool(rows), "slots": rows, "total": total, "missing": missing}
