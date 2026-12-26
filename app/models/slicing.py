"""Slicer profiles and slice jobs (Phase 4)."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, UTCDateTime, utcnow

SLICERS = ("orcaslicer", "bambu_studio")
PROFILE_KINDS = ("machine", "process", "filament")


class SlicerProfile(Base):
    """A registered *full* slicer settings JSON (machine / process / filament).

    Only the path and a content hash are stored; the file itself is never copied, modified or deleted.
    """

    __tablename__ = "slicer_profiles"

    id: Mapped[int] = mapped_column(primary_key=True)
    slicer: Mapped[str] = mapped_column(String(16), index=True)
    kind: Mapped[str] = mapped_column(String(12), index=True)
    name: Mapped[str] = mapped_column(String(200))
    path: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(String(64))
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class SliceJob(Base):
    """One slicer run. Interim stand-in for the Phase 6 job engine (see DECISIONS D2/D18)."""

    __tablename__ = "slice_jobs"

    id: Mapped[int] = mapped_column(primary_key=True)
    # queued | running | completed | failed | cancelled | interrupted
    status: Mapped[str] = mapped_column(String(16), index=True, default="queued")
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id"), index=True)
    product_id: Mapped[int | None] = mapped_column(ForeignKey("products.id", ondelete="SET NULL"), index=True)
    slicer: Mapped[str] = mapped_column(String(16))
    plate: Mapped[int] = mapped_column(Integer, default=0)  # 0 = all plates (documented)
    profile_ids_json: Mapped[list | None] = mapped_column(JSON)
    # Everything needed to reproduce the run: input hash, executable, profile hashes, exact argv.
    inputs_json: Mapped[dict | None] = mapped_column(JSON)
    command_json: Mapped[list | None] = mapped_column(JSON)
    exit_code: Mapped[int | None] = mapped_column(Integer)
    output_dir: Mapped[str | None] = mapped_column(Text)
    output_3mf: Mapped[str | None] = mapped_column(Text)
    log_tail: Mapped[str | None] = mapped_column(Text)
    error_text: Mapped[str | None] = mapped_column(Text)
    # Statistics read back from the slicer's own output (null = not reported, never zero-filled).
    print_time_seconds: Mapped[float | None] = mapped_column(Float)
    filament_grams: Mapped[float | None] = mapped_column(Float)
    filament_meters: Mapped[float | None] = mapped_column(Float)
    result_json: Mapped[dict | None] = mapped_column(JSON)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
