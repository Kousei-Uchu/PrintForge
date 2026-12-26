"""Indexed 3D-printing assets (loose files and archive entries)."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, BigInteger, Boolean, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, UTCDateTime, utcnow


class Asset(Base):
    __tablename__ = "assets"
    __table_args__ = (Index("ix_assets_sha256_availability", "sha256", "availability_status"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    filename: Mapped[str] = mapped_column(String, index=True)
    extension: Mapped[str] = mapped_column(String(16), index=True)
    category: Mapped[str] = mapped_column(String(32), index=True)

    # physical_path is always a real file on disk (the archive itself for archive entries).
    physical_path: Mapped[str] = mapped_column(Text, index=True)
    internal_path: Mapped[str | None] = mapped_column(Text)
    virtual_path: Mapped[str] = mapped_column(Text, unique=True)
    source_type: Mapped[str] = mapped_column(String(16), default="file", index=True)  # file | archive_entry
    archive_id: Mapped[int | None] = mapped_column(
        ForeignKey("archives.id", ondelete="SET NULL"), index=True
    )

    file_size: Mapped[int | None] = mapped_column(BigInteger)
    modified_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    fs_created_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    sha256: Mapped[str | None] = mapped_column(String(64), index=True)
    metadata_json: Mapped[dict | None] = mapped_column(JSON)

    # available | missing | inaccessible | excluded
    availability_status: Mapped[str] = mapped_column(String(16), default="available", index=True)
    # indexed | hash_failed | metadata_failed
    scan_status: Mapped[str] = mapped_column(String(24), default="indexed")
    scan_error: Mapped[str | None] = mapped_column(Text)

    last_seen_scan_id: Mapped[int | None] = mapped_column(
        ForeignKey("scan_runs.id", ondelete="SET NULL"), index=True
    )
    last_indexed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    # Where the file was downloaded from (D74): the host and URLs from Windows Zone.Identifier, macOS kMDItemWhereFroms or Linux xdg origin
    source_host: Mapped[str | None] = mapped_column(String(253), index=True)
    source_url: Mapped[str | None] = mapped_column(Text)
    referrer_url: Mapped[str | None] = mapped_column(Text)
    source_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime)    # when the file system was last asked (null = never)
    # Library clean-up (D59): what kind of file this is, which app saved it, which project it belongs to and how it relates to the other copies
    print_role: Mapped[str | None] = mapped_column(String(24), index=True)      # model | cad_source | sliced_project | toolpath | slicer_config | image | document | other
    role_note: Mapped[str | None] = mapped_column(String(200))
    origin_app: Mapped[str | None] = mapped_column(String(24), index=True)      # for 3MF: orcaslicer | bambu_studio | ...
    project_group_id: Mapped[int | None] = mapped_column(ForeignKey("project_groups.id", ondelete="SET NULL"), index=True)
    group_role: Mapped[str | None] = mapped_column(String(16))                  # primary | older_version | duplicate | member
    hidden: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0", index=True)    # hidden from the lists, never deleted
    analysed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    # Scripting and slicer choice (D60)
    preferred_slicer: Mapped[str | None] = mapped_column(String(16))               # orcaslicer | bambu_studio: overrides the slicer chosen from the file
    open_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")  # times opened in Forge (viewed, opened in a slicer, sliced)
    last_opened_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)
