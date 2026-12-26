"""Product-to-asset relationships (spec 15.4) and per-product matching state."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import Integer, JSON, Boolean, Float, ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, UTCDateTime, utcnow

RELATIONSHIP_TYPES = ("primary_model", "additional_component", "variant_model", "shared_model", "reference_asset")
LINK_STATUSES = ("suggested", "confirmed", "rejected")
PRODUCT_FLAGS = ("no_local_model", "externally_manufactured", "excluded")


class ProductAsset(Base):
    """Many-to-many link. One asset can serve many products and a product can use many assets."""

    __tablename__ = "product_assets"
    __table_args__ = (Index("ix_product_assets_product_status", "product_id", "status"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"), index=True)
    variant_id: Mapped[int | None] = mapped_column(ForeignKey("variants.id", ondelete="CASCADE"), index=True)
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id", ondelete="CASCADE"), index=True)
    relationship_type: Mapped[str] = mapped_column(String(24), default="primary_model")
    # how many of this file make one complete product (e.g. 2 handles per mug): used to count complete sets on a plate
    quantity: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    match_method: Mapped[str] = mapped_column(String(16))  # auto_score | manual | auto_confirm
    match_score: Mapped[float | None] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(10), default="suggested", index=True)  # suggested|confirmed|rejected
    is_confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    confirmed_by: Mapped[str | None] = mapped_column(String(64))
    explanation_json: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class ProductMatchState(Base):
    """When a product was last evaluated, and an optional user override flag."""

    __tablename__ = "product_match_states"

    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"), primary_key=True)
    flag: Mapped[str | None] = mapped_column(String(24), index=True)  # no_local_model|externally_manufactured|excluded
    note: Mapped[str | None] = mapped_column(Text)
    last_evaluated_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)
