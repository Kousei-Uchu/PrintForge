"""Project groups: the files, folders and zips that are really one project (DECISIONS D59)."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, UTCDateTime, utcnow


class ProjectGroup(Base):
    __tablename__ = "project_groups"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), index=True)
    key: Mapped[str] = mapped_column(String(300), index=True)                   # the normalised project name the grouping used
    status: Mapped[str] = mapped_column(String(12), default="proposed", index=True)   # proposed | confirmed | ignored
    origin: Mapped[str] = mapped_column(String(8), default="auto")              # auto | user
    primary_asset_id: Mapped[int | None] = mapped_column(Integer)               # the most recently modified main file (not a foreign key: avoids a cycle)
    file_count: Mapped[int] = mapped_column(Integer, default=0)
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class UserScript(Base):
    """A script the owner saved in the in-app editor (D60)."""
    __tablename__ = "user_scripts"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    description: Mapped[str | None] = mapped_column(String(300))
    code: Mapped[str] = mapped_column(Text)
    last_run_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_run_state: Mapped[str | None] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class FileMove(Base):
    """One file move made by a script, so it can be undone (D60). The file is never deleted by Forge: a 'removal' is a move to the quarantine folder."""
    __tablename__ = "file_moves"

    id: Mapped[int] = mapped_column(primary_key=True)
    batch: Mapped[str] = mapped_column(String(40), index=True)                 # one script run
    asset_id: Mapped[int | None] = mapped_column(ForeignKey("assets.id", ondelete="SET NULL"), index=True)
    from_path: Mapped[str] = mapped_column(String(2000))
    to_path: Mapped[str] = mapped_column(String(2000))
    sha256: Mapped[str | None] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(12), default="move")             # move | quarantine
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    undone_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
