"""Scripting interface: data for scripts, actions, scripts and runs (DECISIONS D60). Used by the `forge` module that scripts import and by the editor page."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.dependencies import get_config, get_db, get_registry
from app.core.config import AppConfig
from app.core.exceptions import ForgeError
from app.models.asset import Asset
from app.models.library import UserScript
from app.models.production import Filament, Printer
from app.models.product import Product
from app.services.asset_indexer.formats import FormatRegistry
from app.services.assisted import queue as queue_svc
from app.services.scripting import check as check_mod
from app.services.scripting import examples, export, ops, schema, zone

router = APIRouter(prefix="/api/scripting", tags=["scripting"])


@router.get("/assets")
def assets(view: str = "all", role: str | None = None, origin_app: str | None = None, ext: str | None = None, source_type: str | None = None,
           group_id: int | None = None, q: str | None = None, availability: str | None = "available", include_metadata: bool = False,
           db: Session = Depends(get_db)) -> dict[str, Any]:
    """Every asset as a plain dict (3MF facts flattened), optionally pre-filtered here so a script does not have to download everything."""
    rows = export.export_assets(db, view=view, role=role, origin_app=origin_app, ext=ext, source_type=source_type, group_id=group_id, q=q,
                                availability=availability or None, include_metadata=include_metadata)
    return {"count": len(rows), "items": rows}


@router.get("/projects")
def projects(db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"items": export.export_projects(db)}


@router.get("/products")
def products(db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"items": export.export_table(db, Product)}


@router.get("/filaments")
def filaments(db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"items": export.export_table(db, Filament)}


@router.get("/printers")
def printers(db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"items": export.export_table(db, Printer)}


@router.get("/queue")
def queue(db: Session = Depends(get_db)) -> dict[str, Any]:
    return queue_svc.list_queue(db)


class OpsIn(BaseModel):
    ops: list[dict[str, Any]] = Field(min_length=1, max_length=2000)
    dry_run: bool = True
    batch: str | None = Field(None, max_length=40, description="groups the file moves of one run so they can be undone together")


@router.post("/ops")
def run_operations(body: OpsIn, request: Request, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config),
                   reg: FormatRegistry = Depends(get_registry)) -> dict[str, Any]:
    """Check (dry_run true, the default) or carry out a list of actions. One failing action does not stop the rest."""
    batch = body.batch or uuid.uuid4().hex[:12]
    res = ops.run_ops(db, cfg, reg, request.app.state, body.ops, dry_run=body.dry_run, batch=batch)
    return {"batch": batch, "dry_run": body.dry_run, "ok": sum(1 for r in res if r["ok"]), "failed": sum(1 for r in res if not r["ok"]), "results": res}


class ZoneIn(BaseModel):
    ids: list[int] = Field(max_length=100_000)


@router.post("/zone")
def zones(body: ZoneIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Where each file was downloaded from (Windows 'Mark of the Web'; for a file inside a zip, the zip's). Empty answers elsewhere."""
    out: dict[str, Any] = {}
    cache: dict[str, Any] = {}
    for a in db.query(Asset).filter(Asset.id.in_(body.ids)).all():
        if a.physical_path not in cache:
            cache[a.physical_path] = zone.zone_of(a.physical_path)
        out[str(a.id)] = cache[a.physical_path]
    return {"supported": zone.IS_WINDOWS, "zones": out}


class SqlIn(BaseModel):
    sql: str = Field(max_length=20_000)
    params: list[Any] = Field(default_factory=list)
    limit: int = Field(50_000, ge=1, le=200_000)


@router.post("/sql")
def sql(body: SqlIn, cfg: AppConfig = Depends(get_config)) -> dict[str, Any]:
    """A read-only SELECT against the Forge database (its own read-only connection; one statement)."""
    try:
        return export.read_sql(str(cfg.db_path), body.sql, body.params, body.limit)
    except ValueError as exc:
        raise ForgeError(str(exc)) from exc
    except Exception as exc:
        raise ForgeError(f"the query failed: {exc}") from exc


# --- scripts, checking and running ------------------------------------------------------------------------------------------------------
scripts_router = APIRouter(prefix="/api/scripts", tags=["scripting"])


@scripts_router.get("/api")
def api_reference() -> dict[str, Any]:
    """Everything the editor needs for autocomplete and hints: names, signatures, docs, return types (read from the forge module itself)."""
    return schema.api_schema()


class CheckIn(BaseModel):
    code: str = Field(max_length=500_000)


@scripts_router.post("/check")
def check_script(body: CheckIn) -> dict[str, Any]:
    """Problems in a script (syntax, unknown names, wrong names on assets and projects). Never blocks running."""
    return {"diagnostics": check_mod.check(body.code)}


@scripts_router.get("/examples")
def examples_list() -> dict[str, Any]:
    return {"items": examples.EXAMPLES}


class SaveIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    code: str = Field(max_length=500_000)
    description: str | None = Field(None, max_length=300)


def _script_dict(s: UserScript, with_code: bool = True) -> dict[str, Any]:
    d = {"id": s.id, "name": s.name, "description": s.description, "last_run_at": s.last_run_at, "last_run_state": s.last_run_state, "updated_at": s.updated_at}
    if with_code:
        d["code"] = s.code
    return d


@scripts_router.get("")
def saved_scripts(db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"items": [_script_dict(s, False) for s in db.scalars(select(UserScript).order_by(UserScript.name)).all()]}


@scripts_router.get("/saved/{script_id}")
def get_saved(script_id: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    s = db.get(UserScript, script_id)
    if s is None:
        raise HTTPException(404, "script not found")
    return _script_dict(s)


@scripts_router.put("")
def save_script(body: SaveIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Create or replace the script with this name."""
    s = db.scalar(select(UserScript).where(UserScript.name == body.name))
    if s is None:
        s = UserScript(name=body.name, code=body.code, description=body.description)
        db.add(s)
    else:
        s.code, s.description = body.code, body.description
    db.commit()
    return _script_dict(s)


@scripts_router.delete("/saved/{script_id}")
def delete_script(script_id: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    s = db.get(UserScript, script_id)
    if s is None:
        raise HTTPException(404, "script not found")
    db.delete(s)
    db.commit()
    return {"deleted": script_id}


class RunIn(BaseModel):
    code: str = Field(max_length=500_000)
    mode: Literal["dry", "apply"] = "dry"
    timeout: int = Field(300, ge=5, le=6 * 3600)
    name: str | None = Field(None, max_length=120)


@scripts_router.post("/run", status_code=202)
def run_script(body: RunIn, request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Start a script in its own process. mode 'dry' only checks the actions; 'apply' carries them out."""
    errs = [d for d in check_mod.check(body.code) if d["severity"] == "error" and d["message"].startswith("Syntax")]
    if errs:
        raise ForgeError(f"line {errs[0]['line']}: {errs[0]['message']}")
    run = request.app.state.script_runner.start(body.code, body.mode, body.timeout, str(request.base_url), body.name)
    if body.name:
        s = db.scalar(select(UserScript).where(UserScript.name == body.name))
        if s is not None:
            s.last_run_at, s.last_run_state = datetime.now(timezone.utc), body.mode
            db.commit()
    return run.snapshot()


@scripts_router.get("/runs")
def list_runs(request: Request) -> dict[str, Any]:
    return {"items": request.app.state.script_runner.list()}


@scripts_router.get("/runs/{run_id}")
def get_run(run_id: str, request: Request, since: int = 0) -> dict[str, Any]:
    r = request.app.state.script_runner.get(run_id)
    if r is None:
        raise HTTPException(404, "run not found (only the last 30 are kept)")
    return r.snapshot(since)


@scripts_router.post("/runs/{run_id}/cancel")
def cancel_run(run_id: str, request: Request) -> dict[str, Any]:
    return {"cancelled": request.app.state.script_runner.cancel(run_id)}
