"""Forge application factory.

Run:  uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8765
"""
from __future__ import annotations

import hashlib
import logging
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.api.routes import cast as cast_routes
from app.api.routes import flow, sizes, variant_sources, weights
from app.api.routes import changes as changes_routes
from app.api.routes import jointlab as jointlab_routes
from app.services import jointlab, obscast
from app.api.routes import writeback as writeback_routes
from app.services.shopify.writeback import WritebackDisabled
from app.api.routes import agent, analytics, mcp as mcp_routes, autopilot as autopilot_routes, assisted, assets, catalogue, consumables, filaments, health, history, jobs, library, matching, parts, plates, production, products, scripting, settings, slicing
from app.core.config import AppConfig, load_config
from app.core.database import create_db_engine, make_session_factory, run_migrations
from app.core.exceptions import ForgeError, NotFoundError, PermissionDeniedError, ScanAlreadyRunningError
from app.core.logging import setup_logging
from app.services.asset_indexer.formats import FormatRegistry
from app.services.agent import tasks as agent_tasks
from app.services.agent.ollama import OllamaClient
from app.services.filaments.web_search import WebSearch
from app.services.library.analyse import LibraryAnalyser
from app.services.render.builder import SceneBuilder
from app.services.scripting.runner import ScriptRunner
from app.services.agent.runtime import AgentRuntime
from app.services.agent.tools import build_registry
from app.services.asset_indexer.scanner import ScanManager
from app.services.catalogue.store import CatalogueManager, CatalogueStore
from app.services import resources
from app.services.environment import check_ollama, detect_slicers
from app.services import settings_store
from app.services.jobs.engine import JobEngine
from app.services.shopify.synchronisation import SyncManager
from app.services.slicing.service import SliceManager

FRONTEND_DIR = Path(__file__).parent / "frontend"
log = logging.getLogger("forge")


def create_app(config: AppConfig | None = None, registry: FormatRegistry | None = None,
               shopify_client_factory=None, ollama_transport=None, start_workers: bool = True) -> FastAPI:
    cfg = config or load_config()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        setup_logging(cfg.log_dir)
        log.info("starting Forge %s (config: %s)", __version__, cfg.source_path)
        run_migrations(cfg.db_path)
        engine = create_db_engine(cfg.db_path, cfg.database.wal_mode)
        session_factory = make_session_factory(engine)
        app.state.base_settings = settings_store.snapshot(cfg)
        applied = settings_store.apply_overrides(cfg, session_factory)
        if applied:
            log.info("applied saved settings overrides: %s", applied)
        reg = registry or FormatRegistry.from_yaml()
        manager = ScanManager(session_factory, cfg.filesystem, reg, hash_workers=lambda: resources.hash_workers(cfg))
        recovered = manager.recover_interrupted()
        if recovered:
            log.warning("marked %d interrupted scan run(s) from a previous session", recovered)

        sync_manager = SyncManager(session_factory, cfg.shopify, shopify_client_factory)
        if sync_manager.recover_interrupted():
            log.warning("marked interrupted Shopify sync run(s) from a previous session")

        slice_manager = SliceManager(session_factory, cfg)
        if slice_manager.recover_interrupted():
            log.warning("marked interrupted slice job(s) from a previous session")
        app.state.slice_manager = slice_manager
        app.state.sync_manager = sync_manager
        app.state.config = cfg
        app.state.engine = engine
        app.state.session_factory = session_factory
        app.state.registry = reg
        app.state.scan_manager = manager

        # Job engine and agent (Phase 6). Slicer, scan and sync managers are shared with the HTTP routes.
        job_engine = JobEngine(session_factory, cfg)
        runtime = AgentRuntime(cfg=cfg, sf=session_factory, engine=job_engine, scan_manager=manager, sync_manager=sync_manager,
                               slice_manager=slice_manager, registry=reg, tools=build_registry(),
                               ollama_factory=lambda: OllamaClient(cfg.ai, transport=ollama_transport))
        job_engine.runtime = runtime
        agent_tasks.register_all(job_engine)
        rec = job_engine.recover()
        if rec["resumed"] or rec["failed"]:
            log.warning("job recovery after restart: %s", rec)
        app.state.job_engine = job_engine
        app.state.agent_runtime = runtime
        runtime.app_state = app.state
        app.state.ollama_factory = lambda: OllamaClient(cfg.ai, transport=ollama_transport)
        app.state.web_factory = lambda: WebSearch(cfg.spool_scan.web_search)
        app.state.catalogue = CatalogueManager(CatalogueStore(cfg))
        app.state.library_analyser = LibraryAnalyser(session_factory, cfg, registry)
        app.state.scene_builder = SceneBuilder(session_factory, cfg, registry)
        app.state.script_runner = ScriptRunner(cfg)
        if start_workers:
            job_engine.start()

        ai = await check_ollama(cfg.ai)
        log.info("ollama reachable=%s model_installed=%s error=%s", ai["reachable"], ai["model_installed"], ai["error"])
        for name, info in detect_slicers(cfg).items():
            log.info("slicer %s found=%s path=%s", name, info["found"], info["path"])
        try:
            yield
        finally:
            job_engine.stop()
            app.state.catalogue.shutdown()
            manager._cancel.set()
            sync_manager._cancel.set()
            manager.wait(timeout=10)
            sync_manager.wait(timeout=10)
            slice_manager.shutdown()
            engine.dispose()
            obscast.stop()
            jointlab.stop()
            log.info("Forge stopped")

    app = FastAPI(title="Forge", version=__version__, lifespan=lifespan)

    @app.exception_handler(PermissionDeniedError)
    async def _denied(_: Request, exc: PermissionDeniedError) -> JSONResponse:
        return JSONResponse({"detail": str(exc), "code": exc.code}, status_code=403)

    @app.exception_handler(WritebackDisabled)
    async def _wb_off(_: Request, exc: WritebackDisabled) -> JSONResponse:
        return JSONResponse({"detail": str(exc), "code": exc.code}, status_code=409)

    @app.exception_handler(ScanAlreadyRunningError)
    async def _busy(_: Request, exc: ScanAlreadyRunningError) -> JSONResponse:
        return JSONResponse({"detail": str(exc), "code": exc.code}, status_code=409)

    @app.exception_handler(NotFoundError)
    async def _missing(_: Request, exc: NotFoundError) -> JSONResponse:
        return JSONResponse({"detail": str(exc), "code": exc.code}, status_code=404)

    @app.exception_handler(ForgeError)
    async def _forge(_: Request, exc: ForgeError) -> JSONResponse:
        return JSONResponse({"detail": str(exc), "code": exc.code}, status_code=400)

    app.include_router(health.router)
    app.include_router(assets.router)
    app.include_router(library.router)
    app.include_router(scripting.router)
    app.include_router(scripting.scripts_router)
    app.include_router(products.router)
    app.include_router(matching.router)
    app.include_router(plates.router)
    app.include_router(slicing.router)
    app.include_router(production.router)
    app.include_router(filaments.router)
    app.include_router(parts.router)
    app.include_router(consumables.router)
    app.include_router(catalogue.router)
    app.include_router(assisted.router)
    app.include_router(flow.router)
    app.include_router(weights.router)
    app.include_router(sizes.router)
    app.include_router(variant_sources.router)
    app.include_router(writeback_routes.router)
    app.include_router(settings.router)
    app.include_router(jobs.router)
    app.include_router(analytics.router)
    app.include_router(history.router)
    app.include_router(agent.router)
    app.include_router(mcp_routes.router)
    app.include_router(autopilot_routes.router)
    app.include_router(jointlab_routes.router)
    app.include_router(cast_routes.router)
    changes_routes.install(app)

    app.mount("/static", StaticFiles(directory=FRONTEND_DIR / "assets"), name="static")

    # Dev-only live-reload support (used by scripts/dev.bat). No effect in normal runs.
    if os.environ.get("FORGE_DEV") == "1":
        boot_id = str(int(time.time() * 1000))

        def _frontend_fingerprint() -> str:
            h = hashlib.md5()
            for p in sorted((FRONTEND_DIR / "assets").rglob("*")):
                if p.is_file():
                    st = p.stat()
                    h.update(p.relative_to(FRONTEND_DIR).as_posix().encode())
                    h.update(str(st.st_mtime_ns).encode())
                    h.update(str(st.st_size).encode())
            # include index.html too
            idx = FRONTEND_DIR / "index.html"
            if idx.exists():
                st = idx.stat()
                h.update(b"index.html")
                h.update(str(st.st_mtime_ns).encode())
                h.update(str(st.st_size).encode())
            return h.hexdigest()

        @app.get("/api/dev/status", include_in_schema=False)
        def dev_status() -> dict[str, str]:
            # Separate fingerprints so the client can hot-swap CSS without a full reload.
            css_h = hashlib.md5()
            js_h = hashlib.md5()
            for p in sorted((FRONTEND_DIR / "assets").rglob("*")):
                if not p.is_file():
                    continue
                st = p.stat()
                part = f"{p.relative_to(FRONTEND_DIR).as_posix()}:{st.st_mtime_ns}:{st.st_size}".encode()
                if p.suffix.lower() == ".css":
                    css_h.update(part)
                else:
                    js_h.update(part)
            idx = FRONTEND_DIR / "index.html"
            if idx.exists():
                st = idx.stat()
                js_h.update(f"index.html:{st.st_mtime_ns}:{st.st_size}".encode())
            return {"boot": boot_id, "css": css_h.hexdigest(), "js": js_h.hexdigest()}

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(FRONTEND_DIR / "index.html")

    return app
