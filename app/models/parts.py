"""Additional parts bought from other stores (milestone 2): the part, its purchase options, an append-only stock ledger, and the
part slots a product has. See DECISIONS D35 and ROADMAP.md."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import Boolean, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, UTCDateTime, utcnow
from app.models.product import DecimalText


class Part(Base):
    __tablename__ = "parts"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    url: Mapped[str | None] = mapped_column(String(1000))
    image_url: Mapped[str | None] = mapped_column(String(1000))
    notes: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class PartOption(Base):
    """One way the part is bought: a pack of `quantity` for `total_cost`. per_unit = total_cost / quantity."""

    __tablename__ = "part_options"

    id: Mapped[int] = mapped_column(primary_key=True)
    part_id: Mapped[int] = mapped_column(ForeignKey("parts.id", ondelete="CASCADE"), index=True)
    label: Mapped[str | None] = mapped_column(String(200))
    quantity: Mapped[int] = mapped_column(Integer)
    total_cost: Mapped[Decimal] = mapped_column(DecimalText)
    currency: Mapped[str] = mapped_column(String(3), default="AUD")
    url: Mapped[str | None] = mapped_column(String(1000))
    is_selected: Mapped[bool] = mapped_column(Boolean, default=True)   # calculate the part's cost from this option
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class PartStockEntry(Base):
    """Append-only: the stock of a part is the sum of its entries. Nothing here is edited or deleted."""

    __tablename__ = "part_stock_entries"

    id: Mapped[int] = mapped_column(primary_key=True)
    part_id: Mapped[int] = mapped_column(ForeignKey("parts.id", ondelete="CASCADE"), index=True)
    delta: Mapped[int] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(String(24))        # initial | set | adjust | restock | consume
    variant_id: Mapped[int | None] = mapped_column(ForeignKey("variants.id", ondelete="SET NULL"))   # set by the future "mark assembled"
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)


class ProductPartSlot(Base):
    """A named place in a product that needs a part (e.g. "Keyswitch", 1x)."""

    __tablename__ = "product_part_slots"
    __table_args__ = (UniqueConstraint("product_id", "name", name="uq_product_part_slot_name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    quantity: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class ProductPartSlotPart(Base):
    """A part that may fill a slot. The slot is costed at the highest per-unit price among these."""

    __tablename__ = "product_part_slot_parts"
    __table_args__ = (UniqueConstraint("slot_id", "part_id", name="uq_slot_part"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    slot_id: Mapped[int] = mapped_column(ForeignKey("product_part_slots.id", ondelete="CASCADE"), index=True)
    part_id: Mapped[int] = mapped_column(ForeignKey("parts.id", ondelete="CASCADE"), index=True)


class VariantPartChoice(Base):
    """Which part a variant actually used in a slot. NOT USED YET: reserved for the future "mark printed + assembled" step."""

    __tablename__ = "variant_part_choices"
    __table_args__ = (UniqueConstraint("variant_id", "slot_id", name="uq_variant_slot_choice"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    variant_id: Mapped[int] = mapped_column(ForeignKey("variants.id", ondelete="CASCADE"), index=True)
    slot_id: Mapped[int] = mapped_column(ForeignKey("product_part_slots.id", ondelete="CASCADE"))
    part_id: Mapped[int | None] = mapped_column(ForeignKey("parts.id", ondelete="SET NULL"))
