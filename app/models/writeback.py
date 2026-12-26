"""Shopify metafield write-back bookkeeping (spec 7.5).

`shopify_writeback_runs` holds one reviewed plan and what happened when it was applied. The plan is frozen when it is
created: applying writes exactly the values the user (or an approved agent call) saw, never newer ones.
`shopify_metafield_state` records, per product and key, the last value Forge wrote and when, so unchanged values are not
re-sent and a value that someone edited in Shopify since is never silently overwritten.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, UTCDateTime, utcnow

RUN_STATES = ("planned", "queued", "running", "completed", "completed_with_issues", "failed", "cancelled")


class ShopifyWritebackRun(Base):
    __tablename__ = "shopify_writeback_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    status: Mapped[str] = mapped_column(String(24), index=True, default="planned")
    plan_json: Mapped[dict | None] = mapped_column(JSON)      # {"items": [...]} frozen at planning time
    summary_json: Mapped[dict | None] = mapped_column(JSON)   # counts, warnings; filled again when the run finishes
    shop: Mapped[str | None] = mapped_column(String)
    api_version: Mapped[str | None] = mapped_column(String(10))
    created_by: Mapped[str] = mapped_column(String(64), default="user")
    approved_by: Mapped[str | None] = mapped_column(String(96))
    approved_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    job_id: Mapped[int | None] = mapped_column(ForeignKey("agent_jobs.id", ondelete="SET NULL"))
    error_text: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class ShopifyMetafieldState(Base):
    __tablename__ = "shopify_metafield_state"
    __table_args__ = (UniqueConstraint("product_id", "key", name="uq_metafield_state_product_key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"), index=True)
    key: Mapped[str] = mapped_column(String(64))
    type: Mapped[str] = mapped_column(String(40))
    last_value: Mapped[str] = mapped_column(Text)             # canonical form of what Forge last wrote / confirmed
    last_written_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("shopify_writeback_runs.id", ondelete="SET NULL"))
    statistics_id: Mapped[int | None] = mapped_column(Integer)
    cost_id: Mapped[int | None] = mapped_column(Integer)
