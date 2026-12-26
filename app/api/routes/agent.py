"""Agent API (spec 13, 16.4, 19): conversations, model selection, tool-calling check, history, emergency stop."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.dependencies import get_config, get_db
from app.core.config import AppConfig
from app.core.database import utcnow
from app.core.exceptions import InvalidOperationError, NotFoundError
from app.models.agent import AgentJob, AgentMemory, AgentMessage, AgentSession, AgentToolCall
from app.models.audit_log import record_audit
from app.services.agent import memory
from app.services.agent.serialize import to_jsonable
from app.services.agent.tools.base import effective_level
from app.services.jobs.engine import HALT_KEY, JobEngine, approval_to_dict, job_to_dict

router = APIRouter(prefix="/api/agent", tags=["agent"])
ACTIVE_TURN = ("queued", "discovering", "awaiting_approval", "paused")


class MessageIn(BaseModel):
    message: str = Field(..., min_length=1, max_length=8000)
    session_id: int | None = Field(None, ge=1)


class ModelIn(BaseModel):
    model: str = Field(..., min_length=1, max_length=120)


class PreferenceIn(BaseModel):
    value: Any


class SessionIn(BaseModel):
    title: str | None = Field(None, max_length=200)


def _eng(request: Request) -> JobEngine:
    return request.app.state.job_engine


def _rt(request: Request):
    return request.app.state.agent_runtime


def _require_enabled(cfg: AppConfig) -> None:
    if not cfg.agent.enabled:
        raise InvalidOperationError("the assistant is disabled (agent.enabled: false in config.yaml)")


def message_dict(m: AgentMessage) -> dict[str, Any]:
    return {"id": m.id, "role": m.role, "content": m.content, "tool_calls": m.tool_calls_json, "tool_name": m.tool_name,
            "tool_call_id": m.tool_call_row_id, "job_id": m.job_id, "created_at": m.created_at}


def tool_call_dict(t: AgentToolCall, with_result: bool = True) -> dict[str, Any]:
    d = {"id": t.id, "session_id": t.session_id, "job_id": t.job_id, "iteration": t.iteration, "tool_name": t.tool_name,
         "arguments": t.arguments_json, "status": t.status, "error": t.error_text, "created_at": t.created_at, "finished_at": t.finished_at}
    if with_result:
        d["result"] = t.result_json
    return d


# ----------------------------------------------------------------------------- status, models, probe

@router.get("/status")
def status(request: Request, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict:
    rt, eng = _rt(request), _eng(request)
    model = memory.selected_model(db, cfg.ai.model)
    oll = rt.ollama().status(model)
    probe = memory.get_probe(db, model)
    pending = len(eng.list_approvals(status="pending"))
    return {"enabled": cfg.agent.enabled, "ollama": oll, "model": model, "tool_calling_probe": probe,
            "probe_required": cfg.agent.require_tool_calling_probe, "halt": eng.halt_info(), "pending_approvals": pending,
            "tools": len(rt.tools.names()), "max_tool_iterations": cfg.ai.max_tool_iterations}


@router.get("/models")
def models(request: Request, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict:
    model = memory.selected_model(db, cfg.ai.model)
    st = _rt(request).ollama().status(model)
    return {"selected": model, "configured_default": cfg.ai.model, "reachable": st["reachable"], "models": st["models"], "error": st["error"]}


@router.put("/model")
def select_model(body: ModelIn, request: Request, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict:
    st = _rt(request).ollama().status(body.model)
    if st["reachable"] and not st["model_installed"]:
        raise InvalidOperationError(f"model {body.model!r} is not installed on the Ollama server. Installed: {', '.join(st['models']) or 'none'}")
    memory.set_selected_model(db, body.model)
    db.commit()
    return {"selected": body.model, "reachable": st["reachable"], "tool_calling_probe": memory.get_probe(db, body.model)}


@router.post("/probe")
def probe(request: Request, body: ModelIn | None = None, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict:
    """Test the model's real tool-calling behaviour (spec 13.2). Takes a while on a cold model."""
    model = body.model if body else memory.selected_model(db, cfg.ai.model)
    res = _rt(request).ollama().probe_tool_calling(model)
    if not res.get("retryable"):
        memory.save_probe(db, model, res, utcnow().isoformat())
        db.commit()
    return res


# ----------------------------------------------------------------------------- conversations

@router.post("/sessions", status_code=201)
def new_session(body: SessionIn | None = None, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict:
    s = AgentSession(title=(body.title if body and body.title else "New conversation"), model=memory.selected_model(db, cfg.ai.model))
    db.add(s)
    db.commit()
    return {"id": s.id, "title": s.title}


@router.get("/sessions")
def sessions(db: Session = Depends(get_db), limit: int = Query(50, ge=1, le=200)) -> dict:
    rows = db.scalars(select(AgentSession).order_by(AgentSession.updated_at.desc()).limit(limit)).all()
    counts = dict(db.execute(select(AgentMessage.session_id, func.count()).group_by(AgentMessage.session_id)).all())
    return {"items": [{"id": s.id, "title": s.title, "model": s.model, "messages": counts.get(s.id, 0),
                       "created_at": s.created_at, "updated_at": s.updated_at} for s in rows]}


@router.get("/sessions/{session_id}")
def session_detail(session_id: int, request: Request, db: Session = Depends(get_db)) -> dict:
    s = db.get(AgentSession, session_id)
    if s is None:
        raise NotFoundError("conversation not found")
    msgs = db.scalars(select(AgentMessage).where(AgentMessage.session_id == session_id).order_by(AgentMessage.id)).all()
    calls = db.scalars(select(AgentToolCall).where(AgentToolCall.session_id == session_id).order_by(AgentToolCall.id)).all()
    active = db.scalars(select(AgentJob).where(AgentJob.session_id == session_id, AgentJob.task_type == "agent_run",
                                               AgentJob.status.in_(ACTIVE_TURN + ("discovering",))).order_by(AgentJob.id.desc())).first()
    # also treat any not-yet-terminal turn as active (a turn between iterations is "queued")
    approvals = _eng(request).list_approvals(status="pending", session_id=session_id)
    return {"id": s.id, "title": s.title, "model": s.model, "messages": [message_dict(m) for m in msgs],
            "tool_calls": [tool_call_dict(c) for c in calls], "active_job": job_to_dict(active) if active else None,
            "pending_approvals": approvals}


@router.delete("/sessions/{session_id}", status_code=204)
def delete_session(session_id: int, request: Request, db: Session = Depends(get_db)) -> None:
    s = db.get(AgentSession, session_id)
    if s is None:
        raise NotFoundError("conversation not found")
    active = db.scalar(select(func.count()).select_from(AgentJob).where(
        AgentJob.session_id == session_id, AgentJob.task_type == "agent_run", AgentJob.status.notin_(("completed", "failed", "cancelled"))))
    if active:
        raise InvalidOperationError("this conversation has a running turn; cancel it first")
    record_audit(db, actor_type="user", action="agent.session_delete", resource_type="agent_session", resource_id=session_id)
    db.delete(s)
    db.commit()


@router.post("/message", status_code=202)
def send_message(body: MessageIn, request: Request, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict:
    """Store the message and start an assistant turn as a background job. Poll the conversation or stream the job."""
    _require_enabled(cfg)
    eng = _eng(request)
    if eng.halted:
        raise InvalidOperationError("Agent execution is halted (emergency stop). Resume it first.")
    if body.session_id is None:
        s = AgentSession(title=body.message.strip().splitlines()[0][:60] or "New conversation", model=memory.selected_model(db, cfg.ai.model))
        db.add(s)
        db.flush()
    else:
        s = db.get(AgentSession, body.session_id)
        if s is None:
            raise NotFoundError("conversation not found")
        busy = db.scalar(select(func.count()).select_from(AgentJob).where(
            AgentJob.session_id == s.id, AgentJob.task_type == "agent_run", AgentJob.status.notin_(("completed", "failed", "cancelled"))))
        if busy:
            raise InvalidOperationError("the assistant is still working on the previous message; wait for it or cancel it")
        if s.title == "New conversation":
            s.title = body.message.strip().splitlines()[0][:60]
    m = AgentMessage(session_id=s.id, role="user", content=body.message)
    db.add(m)
    s.updated_at = utcnow()
    db.commit()
    jid = eng.enqueue("agent_run", {"session_id": s.id}, session_id=s.id, origin="user", description=f"Assistant: {body.message[:80]}")
    return {"session_id": s.id, "message_id": m.id, "job_id": jid}


@router.get("/jobs")
def agent_jobs(request: Request, session_id: int | None = None, status: str | None = None,
               limit: int = Query(50, ge=1, le=200)) -> dict:
    """Jobs started by or for the assistant: its turns and the jobs its tools created."""
    eng = _eng(request)
    out = eng.list(session_id=session_id, status=status, limit=limit)
    return out


@router.get("/tool-calls")
def tool_calls(db: Session = Depends(get_db), session_id: int | None = None, job_id: int | None = None,
               limit: int = Query(100, ge=1, le=500)) -> dict:
    q = select(AgentToolCall).order_by(AgentToolCall.id.desc()).limit(limit)
    if session_id is not None:
        q = q.where(AgentToolCall.session_id == session_id)
    if job_id is not None:
        q = q.where(AgentToolCall.job_id == job_id)
    return {"items": [tool_call_dict(t) for t in db.scalars(q)]}


@router.get("/tools")
def tools(request: Request, cfg: AppConfig = Depends(get_config)) -> dict:
    return {"items": [{"name": t.name, "category": t.category, "description": t.description, "level": effective_level(t, cfg),
                       "mutates": t.mutates, "input_schema": t.schema()["function"]["parameters"]} for t in _rt(request).tools.specs()]}


# ----------------------------------------------------------------------------- preferences and emergency stop

@router.get("/preferences")
def get_prefs(db: Session = Depends(get_db)) -> dict:
    return {"preferences": memory.get_preferences(db), "allowed_keys": {k: v[0] for k, v in memory.PREFERENCE_KEYS.items()}}


@router.put("/preferences/{key}")
def set_pref(key: str, body: PreferenceIn, db: Session = Depends(get_db)) -> dict:
    val = memory.set_preference(db, key, body.value, actor="user")
    db.commit()
    return {key: val}


@router.delete("/preferences/{key}")
def clear_pref(key: str, db: Session = Depends(get_db)) -> dict:
    memory.clear_preference(db, key, actor="user")
    db.commit()
    return {"cleared": key}


@router.post("/emergency-stop")
def emergency_stop(request: Request) -> dict:
    """Spec 17.4: halt all agent execution and kill slicer, scan and sync processes. New work is refused until resumed."""
    return _eng(request).emergency_stop("emergency stop pressed in the UI")


@router.post("/resume")
def resume(request: Request) -> dict:
    return _eng(request).resume_after_stop()
