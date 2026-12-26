"""Scan bookkeeping: runs, errors, and archives (containers of indexed assets)."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, BigInteger, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, UTCDateTime, utcnow


class ScanRun(Base):
    """One filesystem scan. Interim stand-in for the Phase 6 job engine."""

    __tablename__ = "scan_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    # queued | running | completed | failed | cancelled | interrupted
    status: Mapped[str] = mapped_column(String(16), index=True, default="queued")
    mode: Mapped[str] = mapped_column(String(16), default="incremental")  # incremental | full
    roots_json: Mapped[list | None] = mapped_column(JSON)
    stats_json: Mapped[dict | None] = mapped_column(JSON)
    error_text: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class ScanError(Base):
    """Anything skipped, failed or suspicious during a scan. Nothing is silently ignored."""

    __tablename__ = "scan_errors"

    id: Mapped[int] = mapped_column(primary_key=True)
    scan_run_id: Mapped[int] = mapped_column(ForeignKey("scan_runs.id", ondelete="CASCADE"), index=True)
    path: Mapped[str] = mapped_column(Text)
    internal_path: Mapped[str | None] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(String(48), index=True)
    message: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class Archive(Base):
    """An archive file, or an archive nested inside another archive."""

    __tablename__ = "archives"

    id: Mapped[int] = mapped_column(primary_key=True)
    parent_archive_id: Mapped[int | None] = mapped_column(
        ForeignKey("archives.id", ondelete="CASCADE"), index=True
    )
    physical_path: Mapped[str] = mapped_column(Text, index=True)  # the top-level archive file on disk
    internal_path: Mapped[str | None] = mapped_column(Text)  # chain inside the top-level archive
    virtual_path: Mapped[str] = mapped_column(Text, unique=True)
    format: Mapped[str] = mapped_column(String(16))  # zip | tar | 7z | rar
    file_size: Mapped[int | None] = mapped_column(BigInteger)
    modified_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    sha256: Mapped[str | None] = mapped_column(String(64), index=True)
    # inspected | unsupported | malformed | limit_exceeded | pending
    scan_status: Mapped[str] = mapped_column(String(24), default="pending", index=True)
    error: Mapped[str | None] = mapped_column(Text)
    entry_count: Mapped[int | None] = mapped_column(Integer)
    last_seen_scan_id: Mapped[int | None] = mapped_column(ForeignKey("scan_runs.id", ondelete="SET NULL"))
    last_indexed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)
