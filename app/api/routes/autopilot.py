"""Autopilot: start the one-click pipeline, watch it, read its report (app/services/autopilot.py)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse
from sqlalchemy import select

from app.core.exceptions import InvalidOperationError, NotFoundError
from app.models.agent import ACTIVE_STATES, AgentJob
from app.services.autopilot import AutopilotInput

router = APIRouter(prefix="/api/autopilot", tags=["autopilot"])


def _latest(request: Request) -> dict[str, Any]:
    sf = request.app.state.session_factory
    with sf() as s:
        j = s.scalar(select(AgentJob).where(AgentJob.task_type == "autopilot").order_by(AgentJob.id.desc()).limit(1))
        if j is None:
            return {"job": None}
        res = j.result_json or {}
        return {"job": {"id": j.id, "status": j.status, "stage": j.current_stage, "progress": j.progress, "description": j.description,
                        "started_at": j.started_at, "completed_at": j.completed_at, "events": (j.events_json or [])[-15:],
                        "error": j.error_json, "active": j.status in ACTIVE_STATES or j.status in ("queued", "waiting", "paused"),
                        "summary": res.get("headline"), "counts": res.get("counts"), "needs_you": res.get("needs_you"),
                        "problems": res.get("problems"), "has_report": bool(res.get("report_file"))}}


@router.post("/run", status_code=202)
def run(request: Request, body: AutopilotInput | None = None) -> dict[str, Any]:
    cur = _latest(request)["job"]
    if cur and cur["active"]:
        raise InvalidOperationError(f"autopilot is already running (job {cur['id']}, step '{cur['stage']}')")
    jid = request.app.state.job_engine.enqueue("autopilot", (body or AutopilotInput()).model_dump(), origin="user")
    return {"job_id": jid}


@router.get("/latest")
def latest(request: Request) -> dict[str, Any]:
    return _latest(request)


@router.post("/cancel")
def cancel(request: Request) -> dict[str, Any]:
    cur = _latest(request)["job"]
    if not cur or not cur["active"]:
        raise InvalidOperationError("autopilot is not running")
    return request.app.state.job_engine.cancel(cur["id"])


@router.get("/report/{job_id}")
def report(job_id: int, request: Request) -> FileResponse:
    with request.app.state.session_factory() as s:
        j = s.get(AgentJob, job_id)
        f = ((j.result_json or {}).get("report_file")) if j is not None and j.task_type == "autopilot" else None
    if not f or not Path(f).is_file():
        raise NotFoundError("no report for that run")
    return FileResponse(f, media_type="text/html")
