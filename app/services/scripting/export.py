"""Read-only data for scripts (D60): assets with the stored 3MF facts flattened into plain fields, and the other tables as plain rows."""
from __future__ import annotations

import sqlite3
from datetime import date, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import and_, not_, or_, select
from sqlalchemy.orm import Session

from app.models.asset import Asset
from app.models.library import ProjectGroup
from app.services.library.classify import PRINT_SOURCE_ROLES

META_KEYS = ("origin_version", "application", "filament_slots", "max_filaments_in_object", "object_filaments", "plate_count", "printer_settings_id", "designer",
             "triangle_count", "mesh_count", "object_count", "has_embedded_gcode", "has_geometry", "unit")


def _iso(v: Any) -> Any:
    return v.isoformat() if isinstance(v, (datetime, date)) else v


def export_assets(s: Session, *, view: str = "all", role: str | None = None, origin_app: str | None = None, ext: str | None = None, source_type: str | None = None,
                  group_id: int | None = None, q: str | None = None, availability: str | None = "available", include_metadata: bool = False,
                  limit: int = 200_000) -> list[dict[str, Any]]:
    stmt = select(Asset)
    if availability:
        stmt = stmt.where(Asset.availability_status == availability)
    shown = and_(or_(Asset.print_role.is_(None), Asset.print_role.in_(PRINT_SOURCE_ROLES)), Asset.hidden.is_(False),
                 or_(Asset.group_role.is_(None), Asset.group_role.in_(("primary", "member"))))
    if view == "sources":
        stmt = stmt.where(shown)
    elif view == "other":
        stmt = stmt.where(not_(shown))
    for col, val in ((Asset.print_role, role), (Asset.origin_app, origin_app), (Asset.source_type, source_type), (Asset.project_group_id, group_id)):
        if val is not None:
            stmt = stmt.where(col == val)
    if ext:
        stmt = stmt.where(Asset.extension == ("." + ext.lstrip(".")).lower())
    if q:
        stmt = stmt.where(or_(Asset.filename.icontains(q, autoescape=True), Asset.physical_path.icontains(q, autoescape=True)))
    out: list[dict[str, Any]] = []
    for a in s.scalars(stmt.order_by(Asset.id).limit(limit)):
        meta = a.metadata_json or {}
        d: dict[str, Any] = {
            "id": a.id, "filename": a.filename, "ext": a.extension, "category": a.category, "path": a.physical_path, "internal_path": a.internal_path,
            "in_zip": a.source_type == "archive_entry", "zip_path": a.physical_path if a.source_type == "archive_entry" else None,
            "folder": str(Path(a.physical_path).parent) if a.source_type == "file" else None, "size": a.file_size, "sha256": a.sha256,
            "modified": _iso(a.modified_at), "created": _iso(a.fs_created_at), "available": a.availability_status == "available",
            "role": a.print_role, "role_note": a.role_note, "origin_app": a.origin_app, "group_id": a.project_group_id, "group_role": a.group_role,
            "hidden": bool(a.hidden), "preferred_slicer": a.preferred_slicer, "open_count": a.open_count or 0, "last_opened": _iso(a.last_opened_at),
            "analysed": a.analysed_at is not None,
            "source_host": a.source_host, "source_url": a.source_url, "referrer_url": a.referrer_url,
        }
        for k in META_KEYS:
            if k in meta:
                d[k] = meta[k]
        d["filaments"] = meta.get("max_filaments_in_object") or meta.get("filament_slots")
        if include_metadata:
            d["metadata"] = meta
        out.append(d)
    return out


def export_table(s: Session, model: Any, limit: int = 50_000) -> list[dict[str, Any]]:
    cols = [c.name for c in model.__table__.columns]
    return [{c: _iso(getattr(o, c)) for c in cols} for o in s.scalars(select(model).limit(limit))]


def export_projects(s: Session) -> list[dict[str, Any]]:
    return export_table(s, ProjectGroup)


def read_sql(db_path: str, sql: str, params: list[Any] | None = None, limit: int = 50_000) -> dict[str, Any]:
    """A read-only SELECT against the Forge database, on its own connection opened read-only; one statement, row and time limits."""
    import re
    import time
    text = re.sub(r"(--[^\n]*|/\*.*?\*/)", " ", sql, flags=re.S).strip().rstrip(";").strip()
    if not re.match(r"(?is)^(select|with)\b", text) or ";" in text:
        raise ValueError("only a single SELECT (or WITH ... SELECT) statement is allowed")
    con = sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True, timeout=5)
    try:
        con.execute("PRAGMA query_only=ON")
        deadline = time.time() + 20
        con.set_progress_handler(lambda: 1 if time.time() > deadline else 0, 100_000)
        cur = con.execute(text, params or [])
        cols = [d[0] for d in (cur.description or [])]
        rows = cur.fetchmany(limit + 1)
        return {"columns": cols, "rows": [list(r) for r in rows[:limit]], "truncated": len(rows) > limit}
    finally:
        con.close()
