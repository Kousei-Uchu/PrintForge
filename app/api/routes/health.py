from __future__ import annotations

import asyncio
import platform
import sys
import time
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from app import __version__
from app.api.dependencies import get_config, get_db
from app.core.config import AppConfig
from app.services import resources
from app.services.environment import (check_ollama, check_orca_master_preset, deep_find_blender, detect_blender, detect_slicers, find_orca_presets,
                                      orca_preset_roots, probe_blender, registry_blender, save_confirmed)

router = APIRouter(prefix="/api", tags=["health"])


HEALTH_TTL_SECONDS = 15.0


async def _outside_checks(config: AppConfig) -> dict:
    """The parts of the health report that look outside the database: Ollama over the network, the slicers and Blender on disk. They run at
    the same time (a slow Ollama no longer delays the file checks) and the result is reused for a few seconds (D61)."""
    ai, slicers, blender, orca = await asyncio.gather(
        check_ollama(config.ai), asyncio.to_thread(detect_slicers, config), asyncio.to_thread(detect_blender, config),
        asyncio.to_thread(check_orca_master_preset, config))
    return {"ai": ai, "slicers": slicers, "blender": blender, "orca_master_preset": orca}


@router.get("/health")
async def health(request: Request, fresh: bool = False, config: AppConfig = Depends(get_config), db: Session = Depends(get_db)) -> dict:
    try:
        db.execute(text("SELECT 1"))
        journal = db.execute(text("PRAGMA journal_mode")).scalar()
        db_info = {"ok": True, "path": str(config.db_path), "journal_mode": journal, "error": None}
    except Exception as exc:
        db_info = {"ok": False, "path": str(config.db_path), "journal_mode": None, "error": str(exc)}

    cache = getattr(request.app.state, "health_cache", None)
    now = time.monotonic()
    if fresh or cache is None or now - cache["at"] > HEALTH_TTL_SECONDS:
        cache = {"at": now, "value": await _outside_checks(config)}
        request.app.state.health_cache = cache
    out = cache["value"]
    return {
        "status": "ok" if db_info["ok"] else "degraded",
        "app": {"name": config.application.name, "version": __version__,
                "environment": config.application.environment},
        "runtime": {"python": sys.version.split()[0], "platform": platform.platform()},
        "database": db_info,
        "ai": out["ai"],
        "slicers": out["slicers"],
        "blender": out["blender"],
        "orca_master_preset": out["orca_master_preset"],
        "resources": resources.plan(config),
    }


class BlenderFindIn(BaseModel):
    deep: bool = False          # the slow search of all of C:\\ (only on request, can take minutes)


class BlenderConfirmIn(BaseModel):
    path: str


@router.post("/blender/find")
def blender_find(body: BlenderFindIn, config: AppConfig = Depends(get_config)) -> dict:
    """Look for Blender and suggest a path: registry, usual folders, and (only if asked) a slow search of C:. Nothing is saved or run here (D53.1)."""
    found: list[dict] = []
    reg = registry_blender()
    found += [{"path": p, "via": "Windows registry"} for p in reg]
    det = detect_blender(config)
    if det["path"] and det["path"] not in reg:
        found.append({"path": det["path"], "via": det["detected_via"]})
    deep = {"ran": False, "error": None}
    if body.deep or not found:
        if body.deep:
            deep = deep_find_blender()
            found += [{"path": p, "via": "search of C:\\"} for p in deep["paths"] if p not in {f["path"] for f in found}]
    found.sort(key=lambda f: ("5.3" not in f["path"]))
    return {"candidates": found, "suggested": found[0]["path"] if found else None, "deep_search": deep,
            "hint": None if found else "Nothing found yet. Press the slow search, or enter the path in config.yaml (blender.executable)."}


@router.post("/blender/confirm")
def blender_confirm(body: BlenderConfirmIn, request: Request, config: AppConfig = Depends(get_config)) -> dict:
    """The owner confirms a suggested path. It must be a real blender.exe that answers `--version` like Blender; then it is remembered (D53.1)."""
    p = Path(body.path)
    if p.name.lower() not in ("blender.exe", "blender") or not p.is_file():
        return {"ok": False, "error": "that is not a blender.exe file that exists"}
    res = probe_blender(str(p), config.jobs.probe_timeout_seconds)
    if not res.get("version"):
        return {"ok": False, **res}
    save_confirmed(config, "blender", str(p))
    request.app.state.health_cache = None
    return {"ok": True, **res}


class OrcaConfirmIn(BaseModel):
    path: str


@router.post("/orca/master-preset/find")
def orca_find(config: AppConfig = Depends(get_config)) -> dict:
    """Look for the owner's Orca filament presets and suggest the one called Master. Nothing is saved (D57)."""
    cands = find_orca_presets()
    return {"candidates": cands[:20], "suggested": cands[0]["path"] if cands and cands[0]["master_like"] else None,
            "current": check_orca_master_preset(config), "searched": [str(r / "user") for r in orca_preset_roots()]}


@router.post("/orca/master-preset/confirm")
def orca_confirm(body: OrcaConfirmIn, request: Request, config: AppConfig = Depends(get_config)) -> dict:
    """The owner confirms a preset file as their Orca Master Filament Preset; it must be a readable filament preset (D57)."""
    import json
    p = Path(body.path)
    if p.suffix.lower() != ".json" or not p.is_file():
        return {"ok": False, "error": "that is not a .json preset file that exists"}
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        return {"ok": False, "error": f"could not read it as JSON: {exc}"}
    if not isinstance(data, dict) or data.get("type") not in (None, "filament"):
        return {"ok": False, "error": f"that is a {data.get('type') if isinstance(data, dict) else 'non-object'} preset, not a filament preset"}
    save_confirmed(config, "orca_master_filament_preset", str(p))
    request.app.state.health_cache = None
    return {"ok": True, "name": data.get("name") or p.stem, "path": str(p)}


@router.post("/blender/probe")
def blender_probe(config: AppConfig = Depends(get_config)) -> dict:
    """Run `blender --version` on the located executable. Reports the version only; nothing else about Blender is verified."""
    det = detect_blender(config)
    if not det["found"]:
        return {"ok": False, "version": None, "error": "Blender was not found; set blender.executable in config.yaml", "tried": det["tried"]}
    return {**probe_blender(det["path"], config.jobs.probe_timeout_seconds), "detected_via": det["detected_via"]}
