"""AgentRuntime: the one object that ties the engine, managers, tools and Ollama client together."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from sqlalchemy.orm import Session, sessionmaker

from app.core.config import AppConfig
from app.core.exceptions import PermissionDeniedError
from app.services.agent.ollama import OllamaClient
from app.services.agent.tools.base import ToolContext, ToolRegistry
from app.services.asset_indexer.drives import discover_drives
from app.services.asset_indexer.formats import FormatRegistry
from app.services.files.manager import FileManager
from app.services.jobs.engine import JobEngine
from app.utils.paths import is_within
from app.utils.validation import validate_directory


class AgentRuntime:
    def __init__(self, *, cfg: AppConfig, sf: sessionmaker[Session], engine: JobEngine, scan_manager: Any, sync_manager: Any,
                 slice_manager: Any, registry: FormatRegistry, tools: ToolRegistry,
                 ollama_factory: Callable[[], OllamaClient] | None = None):
        self.cfg, self.sf, self.engine = cfg, sf, engine
        self.scan_manager, self.sync_manager, self.slice_manager = scan_manager, sync_manager, slice_manager
        self.registry, self.tools = registry, tools
        self.files = FileManager(cfg)
        self.app_state: Any = None              # set by the application factory (autopilot needs the library analyser and scene builder)
        self._ollama_factory = ollama_factory or (lambda: OllamaClient(cfg.ai))

    def ollama(self) -> OllamaClient:
        return self._ollama_factory()

    # ------------------------------------------------------------------ jobs started on behalf of a tool call
    def enqueue(self, ctx: ToolContext, task_type: str, data: dict[str, Any]) -> int:
        return self.engine.enqueue(task_type, data, origin="ai_tool_call", session_id=ctx.session_id,
                                   parent_job_id=ctx.job_id)

    # ------------------------------------------------------------------ path policy for the agent (spec 17.2)
    def agent_read_roots(self) -> list[Path]:
        fs = self.cfg.filesystem
        roots = [Path(r) for r in fs.scan_roots]
        return roots or (discover_drives() if fs.scan_drives else [])

    def validated_scan_roots(self, requested: list[str]) -> list[str]:
        """The agent may scan only inside the configured roots (or, with none configured, the discovered drives)."""
        allowed = self.agent_read_roots()
        if not allowed:
            raise PermissionDeniedError("No scan roots are configured; set filesystem.scan_roots")
        out: list[str] = []
        for r in requested:
            p = validate_directory(r)
            if not is_within(p, allowed):
                raise PermissionDeniedError(f"{r} is outside the configured scan roots")
            out.append(str(p))
        return out

    # ------------------------------------------------------------------ emergency stop (spec 17.4)
    def stop_external_processes(self) -> dict[str, Any]:
        """Kill running/queued slicer processes and stop any scan or Shopify sync."""
        from sqlalchemy import select
        from app.models.slicing import SliceJob
        stopped = {"slice_jobs": 0, "scan": False, "shopify_sync": False}
        with self.sf() as s:
            ids = list(s.scalars(select(SliceJob.id).where(SliceJob.status.in_(("queued", "running")))))
        for jid in ids:
            try:
                if self.slice_manager.cancel(jid):
                    stopped["slice_jobs"] += 1
            except Exception:  # noqa: BLE001
                pass
        run_id = self.scan_manager.current_run_id
        if run_id is not None:
            stopped["scan"] = bool(self.scan_manager.cancel(run_id))
        if self.sync_manager.running:
            stopped["shopify_sync"] = bool(self.sync_manager.cancel(self.sync_manager._current))
        return stopped
