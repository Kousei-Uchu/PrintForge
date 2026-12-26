"""Shopify products and variants (spec 15.1, 15.2) and sync run bookkeeping."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import JSON, ForeignKey, Index, String, Text
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator

from app.core.database import Base, UTCDateTime, utcnow


class DecimalText(TypeDecorator):
    """Decimal stored as text in SQLite: exact, never passes through float."""

    impl = String
    cache_ok = True

    def process_bind_param(self, value: Decimal | str | None, dialect: Dialect) -> str | None:
        return None if value is None else str(Decimal(str(value)))

    def process_result_value(self, value: str | None, dialect: Dialect) -> Decimal | None:
        return None if value is None else Decimal(value)


class Product(Base):
    __tablename__ = "products"

    id: Mapped[int] = mapped_column(primary_key=True)
    shopify_gid: Mapped[str] = mapped_column(String, unique=True)
    title: Mapped[str] = mapped_column(Text, index=True)
    handle: Mapped[str | None] = mapped_column(String, index=True)
    description: Mapped[str | None] = mapped_column(Text)
    vendor: Mapped[str | None] = mapped_column(String)
    product_type: Mapped[str | None] = mapped_column(String, index=True)
    status: Mapped[str | None] = mapped_column(String(16), index=True)  # ACTIVE|DRAFT|ARCHIVED|UNLISTED
    tags_json: Mapped[list | None] = mapped_column(JSON)
    # [{"id", "handle", "title"}] the Shopify collections the product is in (null = not synced since collections were added)
    collections_json: Mapped[list | None] = mapped_column(JSON)
    # options, featured image URL, shop domain, description_html ...
    metadata_json: Mapped[dict | None] = mapped_column(JSON)
    shopify_updated_at: Mapped[datetime | None] = mapped_column(UTCDateTime, index=True)
    last_synced_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    # present: seen in the latest full sync. missing: not returned by a completed full sync (deleted or
    # no longer visible to this app). Rows are never deleted: mappings and history may depend on them.
    remote_state: Mapped[str] = mapped_column(String(10), default="present", index=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)

    variants: Mapped[list["Variant"]] = relationship(back_populates="product", order_by="Variant.position")


class Variant(Base):
    __tablename__ = "variants"
    __table_args__ = (Index("ix_variants_sku", "sku"),)  # deliberately NOT unique (spec 15.2)

    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"), index=True)
    shopify_gid: Mapped[str] = mapped_column(String, unique=True)
    sku: Mapped[str | None] = mapped_column(String)  # may be null, duplicated or change
    title: Mapped[str | None] = mapped_column(Text)
    position: Mapped[int | None] = mapped_column()
    price: Mapped[Decimal | None] = mapped_column(DecimalText)
    currency: Mapped[str | None] = mapped_column(String(3))
    options_json: Mapped[list | None] = mapped_column(JSON)
    metadata_json: Mapped[dict | None] = mapped_column(JSON)
    # Shopify inventoryItem.measurement.weight as given (value + unit GRAMS|KILOGRAMS|OUNCES|POUNDS). Null = not set in Shopify.
    weight_value: Mapped[Decimal | None] = mapped_column(DecimalText)
    weight_unit: Mapped[str | None] = mapped_column(String(12))
    shopify_updated_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    remote_state: Mapped[str] = mapped_column(String(10), default="present")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)

    product: Mapped[Product] = relationship(back_populates="variants")


class ShopifySyncRun(Base):
    __tablename__ = "shopify_sync_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    status: Mapped[str] = mapped_column(String(16), index=True, default="queued")  # queued|running|completed|failed|cancelled|interrupted
    mode: Mapped[str] = mapped_column(String(12), default="incremental")  # incremental | full
    watermark: Mapped[datetime | None] = mapped_column(UTCDateTime)  # updated_at lower bound used
    api_version: Mapped[str | None] = mapped_column(String(10))
    shop: Mapped[str | None] = mapped_column(String)
    stats_json: Mapped[dict | None] = mapped_column(JSON)
    error_text: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
