from __future__ import annotations

from typing import Any, Literal

import threading

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import and_, func, not_, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.dependencies import get_config, get_db, get_registry, get_scan_manager
from app.core.config import AppConfig
from app.core.database import utcnow
from app.core.exceptions import InvalidOperationError, PermissionDeniedError
from app.core.permissions import resolve_scan_roots
from app.services.library.classify import PRINT_SOURCE_ROLES
from app.services.library.usage import touch_opened
from app.models.asset import Asset
from app.models.audit_log import record_audit
from app.models.visual import AssetThumbnail
from app.services import resources
from app.services.vision import images as vimages, render as vrender
from app.models.scan import Archive, ScanError, ScanRun
from app.services.asset_indexer.archive_scanner import ArchiveLimits, ArchiveScanner, archive_format
from app.services.asset_indexer.deduplication import (
    duplicate_counts, duplicate_groups, duplicate_sha_subquery,
)
from app.services.asset_indexer.formats import FormatRegistry
from app.services.asset_indexer.metadata import MetadataLimits, extract_metadata
from app.services.asset_indexer.scanner import ScanManager

router = APIRouter(prefix="/api/assets", tags=["assets"])

SORTABLE = {
    "filename": Asset.filename, "extension": Asset.extension, "category": Asset.category,
    "file_size": Asset.file_size, "modified_at": Asset.modified_at, "last_indexed_at": Asset.last_indexed_at,
}


class ScanRequest(BaseModel):
    roots: list[str] | None = Field(default=None, description="Directories to scan; omit for configured roots/drives")
    full_verify: bool = Field(default=False, description="Re-hash every file and flag silent content changes")


def _summary(a: Asset, dup_counts: dict[str, int] | None = None) -> dict[str, Any]:
    meta = a.metadata_json or {}
    bbox = meta.get("bounding_box") or {}
    return {
        "id": a.id, "filename": a.filename, "extension": a.extension, "category": a.category,
        "physical_path": a.physical_path, "internal_path": a.internal_path, "virtual_path": a.virtual_path,
        "source_type": a.source_type, "archive_id": a.archive_id, "file_size": a.file_size,
        "modified_at": a.modified_at, "sha256": a.sha256, "availability_status": a.availability_status,
        "scan_status": a.scan_status, "last_indexed_at": a.last_indexed_at,
        "inspected": meta.get("inspected"), "triangle_count": meta.get("triangle_count"),
        "dimensions": bbox.get("size"), "units": meta.get("units"),
        "duplicate_count": (dup_counts or {}).get(a.sha256 or "", 1) if a.sha256 else None,
        "print_role": a.print_role, "role_note": a.role_note, "origin_app": a.origin_app, "origin_version": meta.get("origin_version"),
        "source_host": a.source_host, "source_url": a.source_url, "referrer_url": a.referrer_url,
        "filament_slots": meta.get("filament_slots"), "max_filaments_in_object": meta.get("max_filaments_in_object"),
        "project_group_id": a.project_group_id, "group_role": a.group_role, "hidden": bool(a.hidden),
        "preferred_slicer": a.preferred_slicer, "open_count": a.open_count or 0, "last_opened_at": a.last_opened_at,
    }


def _scan_dict(run: ScanRun) -> dict[str, Any]:
    return {"id": run.id, "status": run.status, "mode": run.mode, "roots": run.roots_json,
            "stats": run.stats_json, "error": run.error_text, "created_at": run.created_at,
            "started_at": run.started_at, "finished_at": run.finished_at}


# ------------------------------------------------------------------ scans (declared before /{id})

@router.post("/scan", status_code=202)
def start_scan(body: ScanRequest | None = None, config: AppConfig = Depends(get_config),
               manager: ScanManager = Depends(get_scan_manager)) -> dict:
    body = body or ScanRequest()
    roots = resolve_scan_roots(body.roots, config)
    run_id = manager.start(roots, full_verify=body.full_verify, actor_type="user")
    return {"scan_id": run_id, "status": "queued", "roots": [str(r) for r in roots]}


@router.get("/scans")
def list_scans(limit: int = Query(20, ge=1, le=100), db: Session = Depends(get_db)) -> dict:
    runs = db.scalars(select(ScanRun).order_by(ScanRun.id.desc()).limit(limit)).all()
    return {"items": [_scan_dict(r) for r in runs]}


@router.get("/scans/{scan_id}")
def get_scan(scan_id: int, error_limit: int = Query(100, ge=0, le=1000), db: Session = Depends(get_db)) -> dict:
    run = db.get(ScanRun, scan_id)
    if run is None:
        raise HTTPException(404, "Scan not found")
    errors = db.scalars(select(ScanError).where(ScanError.scan_run_id == scan_id)
                        .order_by(ScanError.id).limit(error_limit)).all()
    total_errors = db.scalar(select(func.count()).select_from(ScanError).where(ScanError.scan_run_id == scan_id))
    out = _scan_dict(run)
    out["error_total"] = total_errors
    out["errors"] = [{"path": e.path, "internal_path": e.internal_path, "kind": e.kind, "message": e.message}
                     for e in errors]
    return out


@router.post("/scans/{scan_id}/cancel")
def cancel_scan(scan_id: int, manager: ScanManager = Depends(get_scan_manager)) -> dict:
    if not manager.cancel(scan_id):
        raise HTTPException(404, "No running scan with that id")
    return {"scan_id": scan_id, "status": "cancelling"}


# ------------------------------------------------------------------ aggregate views

@router.get("/stats")
def stats(db: Session = Depends(get_db)) -> dict:
    def grouped(col) -> dict[str, int]:
        return {k: n for k, n in db.execute(select(col, func.count(Asset.id)).group_by(col).order_by(col))}

    total = db.scalar(select(func.count(Asset.id))) or 0
    dup_groups = db.scalar(select(func.count()).select_from(duplicate_sha_subquery().subquery())) or 0
    last = db.scalar(select(ScanRun).order_by(ScanRun.id.desc()).limit(1))
    return {
        "total_assets": total,
        "total_bytes": db.scalar(select(func.coalesce(func.sum(Asset.file_size), 0))) or 0,
        "by_category": grouped(Asset.category),
        "by_extension": grouped(Asset.extension),
        "by_availability": grouped(Asset.availability_status),
        "by_source_type": grouped(Asset.source_type),
        "archives": db.scalar(select(func.count(Archive.id))) or 0,
        "archives_unsupported": db.scalar(select(func.count(Archive.id)).where(Archive.scan_status == "unsupported")) or 0,
        "duplicate_groups": dup_groups,
        "last_scan": _scan_dict(last) if last else None,
    }


@router.get("/duplicates")
def duplicates(limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
               db: Session = Depends(get_db)) -> dict:
    total, groups = duplicate_groups(db, limit=limit, offset=offset)
    return {"total_groups": total, "items": groups}


@router.get("/formats")
def formats(registry: FormatRegistry = Depends(get_registry)) -> dict:
    from app.services.asset_indexer.metadata import PARSERS
    items = []
    for ext in registry.extensions:
        f = registry.lookup(ext)
        assert f is not None
        items.append({"extension": ext, "category": f.category, "parser": f.parser,
                      "parser_available": f.parser in PARSERS, "slicers": list(f.slicers)})
    return {"items": items}


# ------------------------------------------------------------------ catalogue

@router.get("")
def list_assets(
    q: str | None = None,
    extension: str | None = None,
    category: str | None = None,
    availability: str | None = None,
    source_type: Literal["file", "archive_entry"] | None = None,
    archive_id: int | None = None,
    folder: str | None = Query(None, description="Only assets whose physical path starts with this"),
    duplicates_only: bool = False,
    view: Literal["all", "sources", "other"] = Query("all", description="sources = print files only, newest copy of each (hides G-code, presets, older copies and duplicates); other = what was weeded out"),
    role: str | None = None,
    origin_app: str | None = None,
    group_id: int | None = None,
    source_host: str | None = Query(None, description='Website the file was downloaded from (e.g. makerworld.com); "none" = no download information'),
    sort: Literal["filename", "extension", "category", "file_size", "modified_at", "last_indexed_at"] = "filename",
    order: Literal["asc", "desc"] = "asc",
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> dict:
    stmt = select(Asset)
    if q:
        stmt = stmt.where(Asset.filename.icontains(q, autoescape=True) | Asset.virtual_path.icontains(q, autoescape=True))
    if extension:
        stmt = stmt.where(Asset.extension == (extension if extension.startswith(".") else "." + extension).lower())
    if category:
        stmt = stmt.where(Asset.category == category)
    if availability:
        stmt = stmt.where(Asset.availability_status == availability)
    if source_type:
        stmt = stmt.where(Asset.source_type == source_type)
    if archive_id is not None:
        stmt = stmt.where(Asset.archive_id == archive_id)
    if folder:
        stmt = stmt.where(Asset.physical_path.startswith(folder, autoescape=True))
    if duplicates_only:
        stmt = stmt.where(Asset.sha256.in_(duplicate_sha_subquery()))
    shown = and_(or_(Asset.print_role.is_(None), Asset.print_role.in_(PRINT_SOURCE_ROLES)), Asset.hidden.is_(False),
                 or_(Asset.group_role.is_(None), Asset.group_role.in_(("primary", "member"))))
    if view == "sources":
        stmt = stmt.where(shown)
    elif view == "other":                       # exactly what "sources" leaves out: non-print files, hidden files, older copies and duplicates
        stmt = stmt.where(not_(shown))
    if role:
        stmt = stmt.where(Asset.print_role == role)
    if origin_app:
        stmt = stmt.where(Asset.origin_app == origin_app)
    if group_id is not None:
        stmt = stmt.where(Asset.project_group_id == group_id)
    if source_host:
        h = source_host.strip().lower().removeprefix("www.")
        stmt = stmt.where(Asset.source_host.is_(None) if h == "none" else (Asset.source_host == h) | Asset.source_host.endswith("." + h, autoescape=True))

    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    col = SORTABLE[sort]
    stmt = stmt.order_by(col.desc() if order == "desc" else col.asc(), Asset.id.asc())
    rows = db.scalars(stmt.limit(page_size).offset((page - 1) * page_size)).all()
    dups = duplicate_counts(db, [r.sha256 for r in rows if r.sha256])
    return {"total": total, "page": page, "page_size": page_size, "items": [_summary(r, dups) for r in rows]}


@router.get("/source-hosts")
def source_hosts(db: Session = Depends(get_db)) -> dict[str, Any]:
    """The websites files were downloaded from, with how many files each, and how many files nothing is known about."""
    rows = db.execute(select(Asset.source_host, func.count()).where(Asset.source_host.is_not(None), Asset.availability_status == "available")
                      .group_by(Asset.source_host).order_by(func.count().desc())).all()
    unknown = db.scalar(select(func.count()).select_from(Asset).where(Asset.source_host.is_(None), Asset.availability_status == "available")) or 0
    unchecked = db.scalar(select(func.count()).select_from(Asset).where(Asset.source_checked_at.is_(None))) or 0
    return {"hosts": [{"host": h, "count": n} for h, n in rows], "unknown": unknown, "unchecked": unchecked}


@router.post("/refresh-sources")
def refresh_sources(all_files: bool = False, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Ask the file system where files came from, for files indexed before this existed (or all files again). Reads only; one question per physical file."""
    from sqlalchemy import update
    from app.services.scripting import zone
    stmt = select(Asset.physical_path).where(Asset.availability_status == "available").distinct()
    if not all_files:
        stmt = stmt.where(Asset.source_checked_at.is_(None))
    paths = list(db.scalars(stmt))
    found = 0
    for path in paths:
        try:
            src = zone.source_of(path)
        except Exception:
            src = None
        vals: dict[str, Any] = {"source_checked_at": utcnow()}
        if src:
            vals.update(source_host=src["host"], source_url=src["url"], referrer_url=src["referrer"])
            found += 1
        db.execute(update(Asset).where(Asset.physical_path == path).values(**vals))
    db.commit()
    return {"checked": len(paths), "found": found, "supported": True}


class LocateIn(BaseModel):
    path: str | None = Field(None, description="Full path of a file on this computer (index it if Forge does not know it yet)")
    sha256: str | None = Field(None, description="Content hash of a file chosen in the browser; finds the identical file in the library")
    index_if_missing: bool = True


@router.post("/locate")
def locate_asset(body: LocateIn, request: Request, db: Session = Depends(get_db), config: AppConfig = Depends(get_config),
                 registry: FormatRegistry = Depends(get_registry)) -> dict[str, Any]:
    """Find a library asset from a path (indexing that one file when it is new) or from a content hash."""
    from app.services.asset_indexer import single
    if body.sha256:
        a = db.scalar(select(Asset).where(Asset.sha256 == body.sha256.lower().strip(), Asset.availability_status == "available").order_by(Asset.source_type, Asset.id))
        if a is None:
            return {"found": False, "reason": "no file with identical content is in the library; paste the file's full path instead so Forge can add it"}
        return {"found": True, "indexed_now": False, "asset": _summary(a)}
    if not body.path:
        raise HTTPException(400, "give a path or a sha256")
    a = single.find_by_path(db, body.path)
    indexed_now = False
    if a is None and body.index_if_missing:
        try:
            aid = single.index_file(request.app.state.session_factory, config.filesystem, registry, body.path)
        except (InvalidOperationError, PermissionDeniedError) as exc:
            return {"found": False, "reason": str(exc)}
        db.expire_all()
        a, indexed_now = db.get(Asset, aid), True
    if a is None:
        return {"found": False, "reason": "that file is not in the library yet"}
    return {"found": True, "indexed_now": indexed_now, "asset": _summary(a)}


@router.post("/pick-file")
def pick_file() -> dict[str, Any]:
    """Open this computer's own file dialog (Forge runs on your machine) and return the path chosen. Needs Python's tkinter."""
    import subprocess
    import sys
    code = ("import tkinter as t\nfrom tkinter import filedialog as f\nr=t.Tk();r.withdraw();r.attributes('-topmost',True)\n"
            "print(f.askopenfilename(title='Choose the model file'))")
    try:
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=300)
    except subprocess.TimeoutExpired:
        return {"path": None, "error": "the file dialog was left open too long"}
    if out.returncode:
        return {"path": None, "unsupported": True, "error": "this Python has no file dialog (tkinter). Use the browser file chooser or paste the path."}
    return {"path": out.stdout.strip() or None}


_render_gate: threading.BoundedSemaphore | None = None


def _gate(config: AppConfig) -> threading.BoundedSemaphore:
    """At most a few thumbnails are drawn at once, however many the page asks for (each one reads a file and draws a mesh)."""
    global _render_gate
    if _render_gate is None:
        _render_gate = threading.BoundedSemaphore(resources.workers(config, None, cap=3, per_worker_mb=256))
    return _render_gate


@router.get("/{asset_id}/thumbnail")
def asset_thumbnail(asset_id: int, request: Request, db: Session = Depends(get_db), config: AppConfig = Depends(get_config),
                    registry: FormatRegistry = Depends(get_registry)) -> Response:
    """A picture of the model. Drawn the first time it is asked for (once per file content, kept in the data folder), then served from disk;
    the browser keeps it too. 404 when the file cannot be drawn (not STL, OBJ or 3MF, too large, missing, unreadable) (D61)."""
    a = db.get(Asset, asset_id)
    if a is None or not a.sha256 or (a.extension or "").lower().lstrip(".") not in vrender.RENDERABLE:
        raise HTTPException(404, "No thumbnail for this file")
    etag = f'"{a.sha256}"'
    headers = {"Cache-Control": "private, max-age=86400", "ETag": etag}
    row = db.get(AssetThumbnail, a.sha256)
    ready = row is not None and row.status == "ok" and row.path and (vimages.thumb_dir(config) / row.path).is_file()
    if not ready:
        with _gate(config):
            row = vimages.ensure_thumbnail(db, config, registry, a)
            try:
                db.commit()
            except IntegrityError:                       # another request drew the same picture first
                db.rollback()
                row = db.get(AssetThumbnail, a.sha256)
        if row is None or row.status != "ok" or not row.path or not (vimages.thumb_dir(config) / row.path).is_file():
            raise HTTPException(404, "No thumbnail for this file")
    elif request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    return Response((vimages.thumb_dir(config) / row.path).read_bytes(), media_type="image/png", headers=headers)


@router.get("/{asset_id}")
def get_asset(asset_id: int, db: Session = Depends(get_db)) -> dict:
    a = db.get(Asset, asset_id)
    if a is None:
        raise HTTPException(404, "Asset not found")
    dups = duplicate_counts(db, [a.sha256] if a.sha256 else [])
    out = _summary(a, dups)
    touch_opened(db, a.id)
    db.commit()
    out.update(metadata=a.metadata_json, scan_error=a.scan_error, fs_created_at=a.fs_created_at,
               created_at=a.created_at, updated_at=a.updated_at)
    from app.models.matching import ProductAsset
    from app.models.product import Product
    out["linked_products"] = [
        {"link_id": r.id, "product_id": pr.id, "title": pr.title, "status": r.status, "score": r.match_score,
         "relationship_type": r.relationship_type}
        for r, pr in db.execute(select(ProductAsset, Product).join(Product, Product.id == ProductAsset.product_id)
                                .where(ProductAsset.asset_id == a.id, ProductAsset.status != "rejected"))]
    if a.sha256:
        others = db.scalars(select(Asset).where(Asset.sha256 == a.sha256, Asset.id != a.id,
                                                Asset.availability_status == "available")).all()
        out["duplicates"] = [{"id": o.id, "virtual_path": o.virtual_path} for o in others]
    return out


@router.post("/{asset_id}/inspect")
def inspect_asset(asset_id: int, db: Session = Depends(get_db), config: AppConfig = Depends(get_config),
                  registry: FormatRegistry = Depends(get_registry)) -> dict:
    """Re-extract metadata for one asset from its source (loose file or archive entry)."""
    import os

    a = db.get(Asset, asset_id)
    if a is None:
        raise HTTPException(404, "Asset not found")
    fs = config.filesystem
    mlim = MetadataLimits(fs.metadata_max_topology_triangles, fs.metadata_max_components_triangles)
    stream = None
    try:
        if a.source_type == "file":
            stream = open(a.physical_path, "rb")
        else:
            fmt = archive_format(a.physical_path)
            if fmt is None or a.internal_path is None:
                raise HTTPException(409, "Archive format of this asset is not supported for inspection")
            scanner = ArchiveScanner(ArchiveLimits(max_depth=fs.max_archive_depth, max_entry_bytes=fs.archive_max_entry_bytes,
                                                   max_nested_bytes=fs.archive_max_nested_bytes), registry, mlim)
            stream = scanner.open_entry(a.physical_path, fmt, a.internal_path)
        size = os.fstat(stream.fileno()).st_size if a.source_type == "file" else stream.seek(0, 2)
        stream.seek(0)
        a.metadata_json = extract_metadata(stream, a.extension, size, mlim, registry)
        a.scan_status, a.scan_error = "indexed", None
    except HTTPException:
        raise
    except (OSError, ValueError) as exc:
        raise HTTPException(409, f"Cannot read asset: {type(exc).__name__}: {exc}") from exc
    except Exception as exc:
        a.scan_status, a.scan_error = "metadata_failed", f"{type(exc).__name__}: {exc}"
    finally:
        if stream is not None:
            stream.close()
    record_audit(db, actor_type="user", action="asset.inspect", resource_type="asset", resource_id=a.id,
                 result={"scan_status": a.scan_status})
    db.commit()
    return get_asset(asset_id, db)
