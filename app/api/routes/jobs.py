"""Job queue API (spec 14, 16.9, 19): inspect, enqueue, cancel, pause, resume, retry, approve, export."""
from __future__ import annotations

import json
import time
from typing import Any, Iterator

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from app.core.exceptions import InvalidOperationError
from app.services.agent.serialize import to_jsonable
from app.services.jobs.engine import JobEngine
from app.services.jobs.states import TRANSITIONS

router = APIRouter(prefix="/api", tags=["jobs"])


def _engine(request: Request) -> JobEngine:
    return request.app.state.job_engine


class EnqueueIn(BaseModel):
    task_type: str
    input: dict[str, Any] = Field(default_factory=dict)


class DecisionIn(BaseModel):
    note: str | None = Field(None, max_length=500)


class RetryIn(BaseModel):
    fresh: bool = False


@router.get("/jobs")
def list_jobs(request: Request, status: str | None = None, task_type: str | None = None, session_id: int | None = None,
              top_level: bool = False, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)) -> dict:
    return _engine(request).list(status=status, task_type=task_type, session_id=session_id, top_level=top_level,
                                 limit=limit, offset=offset)


@router.get("/jobs/types")
def job_types(request: Request) -> dict:
    eng = _engine(request)
    return {"items": [{"name": t.name, "summary": t.summary, "stages": [{"name": s.name, "state": s.state} for s in t.stages],
                       "input_schema": t.input_model.model_json_schema()} for t in sorted(eng.tasks.values(), key=lambda t: t.name)
                      if t.name != "agent_run"],
            "states": sorted(TRANSITIONS)}


@router.post("/jobs", status_code=201)
def enqueue(body: EnqueueIn, request: Request) -> dict:
    if body.task_type == "agent_run":
        raise InvalidOperationError("assistant turns are started with POST /api/agent/message")
    jid = _engine(request).enqueue(body.task_type, body.input, origin="user")
    return _engine(request).get(jid)


@router.get("/jobs/{job_id}")
def get_job(job_id: int, request: Request) -> dict:
    return _engine(request).get(job_id)


@router.post("/jobs/{job_id}/cancel")
def cancel(job_id: int, request: Request) -> dict:
    return _engine(request).cancel(job_id)


@router.post("/jobs/{job_id}/pause")
def pause(job_id: int, request: Request) -> dict:
    return _engine(request).pause(job_id)


@router.post("/jobs/{job_id}/resume")
def resume(job_id: int, request: Request) -> dict:
    return _engine(request).resume(job_id)


@router.post("/jobs/{job_id}/retry")
def retry(job_id: int, request: Request, body: RetryIn | None = None) -> dict:
    return _engine(request).retry(job_id, fresh=bool(body and body.fresh))


@router.get("/jobs/{job_id}/export")
def export_job(job_id: int, request: Request) -> JSONResponse:
    """Download a job's full record (input, checkpoints, events, result) as JSON (spec 16.9)."""
    data = to_jsonable(_engine(request).get(job_id))
    return JSONResponse(data, headers={"Content-Disposition": f'attachment; filename="forge-job-{job_id}.json"'})


@router.get("/jobs/{job_id}/stream")
def stream_job(job_id: int, request: Request, max_seconds: int = Query(3600, ge=1, le=7200)) -> StreamingResponse:
    """Server-sent events: a snapshot whenever the job changes, ending when it reaches a final state."""
    eng = _engine(request)
    eng.get(job_id, detail=False)       # 404 early

    def gen() -> Iterator[str]:
        last = None
        end = time.time() + max_seconds
        while time.time() < end:
            j = to_jsonable(eng.get(job_id, detail=False))
            key = (j["status"], j["progress"], j["current_stage"], j["updated_at"], len(j["pending_approvals"]))
            if key != last:
                last = key
                yield f"data: {json.dumps(j)}\n\n"
            if j["status"] in ("completed", "failed", "cancelled"):
                yield "event: end\ndata: {}\n\n"
                return
            time.sleep(0.5)
    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/approvals")
def approvals(request: Request, status: str | None = "pending", job_id: int | None = None, session_id: int | None = None) -> dict:
    return {"items": _engine(request).list_approvals(status=status or None, job_id=job_id, session_id=session_id)}


@router.post("/approvals/{approval_id}/approve")
def approve(approval_id: int, request: Request, body: DecisionIn | None = None) -> dict:
    return _engine(request).decide_approval(approval_id, True, body.note if body else None)


@router.post("/approvals/{approval_id}/reject")
def reject(approval_id: int, request: Request, body: DecisionIn | None = None) -> dict:
    return _engine(request).decide_approval(approval_id, False, body.note if body else None)
