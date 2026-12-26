"""What is on a build plate (derived from a project/sliced 3MF or a mesh) and the user's confirmation of it."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, UTCDateTime, utcnow


class PlateAnalysis(Base):
    __tablename__ = "plate_analyses"
    __table_args__ = (UniqueConstraint("source_kind", "source_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    source_kind: Mapped[str] = mapped_column(String(12))           # slice_job | asset
    source_id: Mapped[int] = mapped_column(Integer, index=True)
    asset_id: Mapped[int | None] = mapped_column(ForeignKey("assets.id", ondelete="SET NULL"), index=True)
    slice_job_id: Mapped[int | None] = mapped_column(ForeignKey("slice_jobs.id", ondelete="CASCADE"), index=True)
    file_sha256: Mapped[str | None] = mapped_column(String(64))    # hash of the analysed file; a different hash makes a confirmation stale
    status: Mapped[str] = mapped_column(String(10), default="auto", index=True)   # auto | confirmed | stale
    analysis_json: Mapped[dict] = mapped_column(JSON)
    overrides_json: Mapped[dict | None] = mapped_column(JSON)      # the user's decisions, keyed by object-group signature
    note: Mapped[str | None] = mapped_column(Text)
    confirmed_by: Mapped[str | None] = mapped_column(String(64))
    confirmed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)
