"""Persistent, SQLite-backed job engine (spec 14).

Design in one paragraph: a *task type* is an ordered list of *stages*. The engine claims a queued job, runs the stages
that have no completed checkpoint, and persists a checkpoint after each one, so a retry or a restart resumes at the
stage that did not finish instead of starting over. A stage can finish, fail, ask for approval, or *yield* (park the
job and come back later, which is how slicing, scans and child jobs are waited on without holding a worker thread).
Failures are classified: external/transient ones are retried with exponential backoff up to ``jobs.retry_limit``,
deterministic ones fail immediately and are never retried automatically.
"""
from __future__ import annotations

import logging
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Callable, Iterator

from pydantic import BaseModel, ValidationError
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from app.core import notify
from app.core.config import AppConfig
from app.core.database import utcnow
from app.core.exceptions import ForgeError, InvalidOperationError, NotFoundError, PermissionDeniedError
from app.models.agent import ACTIVE_STATES, TERMINAL_STATES, AgentApproval, AgentJob, AgentMemory, AgentToolCall
from app.models.audit_log import acting_as, record_audit
from app.services.agent.serialize import to_jsonable
from app.services.jobs.states import check_transition

log = logging.getLogger("forge.jobs")
HALT_KEY = "control.halted"
MAX_EVENTS = 100


# ----------------------------------------------------------------------------- control-flow signals

class RetryableError(ForgeError):
    """An external, probably transient failure (Ollama/Shopify unreachable, slicer interrupted). Retried with backoff."""

    code = "retryable"

    def __init__(self, message: str, delay: float | None = None):
        super().__init__(message)
        self.delay = delay


class Yield(Exception):
    """Park the job and run this stage again after ``delay`` seconds (not a failure, not a retry)."""

    def __init__(self, delay: float | None = None):
        super().__init__("yield")
        self.delay = delay


class AwaitApproval(Exception):
    def __init__(self, approval_id: int):
        super().__init__(f"awaiting approval {approval_id}")
        self.approval_id = approval_id


class ApprovalRejected(ForgeError):
    code = "approval_rejected"


class JobCancelled(ForgeError):
    code = "job_cancelled"


# ----------------------------------------------------------------------------- task definitions

@dataclass
class Stage:
    name: str
    state: str                      # job status while this stage runs (one of ACTIVE_STATES)
    fn: Callable[["JobContext"], dict | None]
    rerun_safe: bool = True         # may it be run again after a crash/restart without harm?


@dataclass
class TaskType:
    name: str
    input_model: type[BaseModel]
    stages: list[Stage]
    describe: Callable[[dict], str] = lambda d: ""
    build_result: Callable[["JobContext"], dict] | None = None
    on_cancel: Callable[["JobEngine", AgentJob], None] | None = None
    summary: str = ""

    def __post_init__(self) -> None:
        for st in self.stages:
            if st.state not in ACTIVE_STATES:
                raise ValueError(f"stage {st.name}: {st.state} is not an active job state")


class JobContext:
    """What a stage function gets. Everything it needs to read, report and persist progress."""

    def __init__(self, engine: "JobEngine", job_id: int, task: TaskType, stage_index: int, input_data: dict,
                 results: dict[str, Any], partial: dict[str, Any]):
        self.engine = engine
        self.job_id = job_id
        self.task = task
        self.stage_index = stage_index
        self.stage = task.stages[stage_index]
        self.input = input_data
        self.results = results          # outputs of completed stages
        self.partial = partial          # this stage's own resumable state (persist with flush_partial)
        self.cfg: AppConfig = engine.cfg
        self.rt = engine.runtime

    # -- database
    @contextmanager
    def session(self) -> Iterator[Session]:
        with self.engine.sf() as s:
            yield s

    # -- control
    def cancelled(self) -> bool:
        with self.engine.sf() as s:
            row = s.get(AgentJob, self.job_id)
            return bool(row and row.cancel_requested) or self.engine.halted

    def check_cancel(self) -> None:
        if self.cancelled():
            raise JobCancelled("cancelled")

    def log(self, message: str) -> None:
        self.engine._event(self.job_id, message)

    def set_progress(self, fraction: float) -> None:
        n = len(self.task.stages)
        value = (self.stage_index + max(0.0, min(1.0, fraction))) / n
        with self.engine.sf() as s:
            s.execute(update(AgentJob).where(AgentJob.id == self.job_id).values(progress=round(value, 4)))
            s.commit()

    def flush_partial(self) -> None:
        self.engine._save_partial(self.job_id, self.stage.name, self.partial)

    def yield_for(self, delay: float | None = None) -> None:
        self.flush_partial()
        raise Yield(delay if delay is not None else self.cfg.jobs.yield_poll_seconds)

    def require_approval(self, key: str, action: str, summary: str, details: dict | None = None) -> None:
        """Return only once the user has approved this exact (job, key). Idempotent across resumes."""
        with self.engine.sf() as s:
            row = s.scalars(select(AgentApproval).where(AgentApproval.job_id == self.job_id, AgentApproval.key == key)
                            .order_by(AgentApproval.id.desc())).first()
            if row is not None:
                if row.status == "approved":
                    return
                if row.status == "rejected":
                    raise ApprovalRejected(row.decision_note or f"approval for '{action}' was rejected")
                if row.status == "pending":
                    raise AwaitApproval(row.id)
            job = s.get(AgentJob, self.job_id)
            new = AgentApproval(job_id=self.job_id, session_id=job.session_id, key=key, action=action, summary=summary,
                                details_json=details)
            s.add(new)
            s.flush()
            record_audit(s, actor_type="background_worker", actor_id=f"job:{self.job_id}", action="approval.request",
                         resource_type="approval", resource_id=new.id, operation={"action": action, "summary": summary})
            s.commit()
            raise AwaitApproval(new.id)


# ----------------------------------------------------------------------------- engine

class JobEngine:
    def __init__(self, session_factory: sessionmaker[Session], cfg: AppConfig):
        self.sf = session_factory
        self.cfg = cfg
        self.runtime: Any = None
        self.tasks: dict[str, TaskType] = {}
        self._threads: list[threading.Thread] = []
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._running: set[int] = set()
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ registry
    def register(self, task: TaskType) -> None:
        self.tasks[task.name] = task

    def task(self, name: str) -> TaskType:
        t = self.tasks.get(name)
        if t is None:
            raise InvalidOperationError(f"unknown task type {name!r}. Known: {', '.join(sorted(self.tasks))}")
        return t

    # ------------------------------------------------------------------ halt (emergency stop flag, persisted)
    @property
    def halted(self) -> bool:
        with self.sf() as s:
            row = s.get(AgentMemory, HALT_KEY)
            return bool(row and (row.value_json or {}).get("halted"))

    def _set_halt(self, value: bool, reason: str | None) -> None:
        with self.sf() as s:
            row = s.get(AgentMemory, HALT_KEY)
            payload = {"halted": value, "reason": reason, "at": utcnow().isoformat()}
            if row is None:
                s.add(AgentMemory(key=HALT_KEY, value_json=payload))
            else:
                row.value_json = payload
            record_audit(s, actor_type="user", action="agent.emergency_stop" if value else "agent.resume",
                         operation={"reason": reason})
            s.commit()

    def halt_info(self) -> dict[str, Any]:
        with self.sf() as s:
            row = s.get(AgentMemory, HALT_KEY)
            return dict(row.value_json) if row else {"halted": False, "reason": None, "at": None}

    # ------------------------------------------------------------------ enqueue
    def enqueue(self, task_type: str, input_data: dict[str, Any] | None = None, *, description: str | None = None,
                parent_job_id: int | None = None, session_id: int | None = None, origin: str = "user",
                fingerprint: str | None = None) -> int:
        if self.halted:
            raise PermissionDeniedError("Agent execution is halted (emergency stop). Resume it before starting new jobs.")
        task = self.task(task_type)
        try:
            data = task.input_model.model_validate(input_data or {}).model_dump(mode="json")
        except ValidationError as exc:
            raise InvalidOperationError(f"invalid input for {task_type}: {exc.errors()[0]['loc']}: {exc.errors()[0]['msg']}") from exc
        with self.sf() as s:
            job = AgentJob(task_type=task_type, description=description or task.describe(data) or task_type,
                           status="queued", input_json=data, parent_job_id=parent_job_id, session_id=session_id,
                           origin=origin, fingerprint=fingerprint, checkpoints_json={}, events_json=[])
            s.add(job)
            s.flush()
            record_audit(s, actor_type="user" if origin == "user" else origin, action="job.enqueue", resource_type="agent_job",
                         resource_id=job.id, operation={"task_type": task_type, "input": data, "parent_job_id": parent_job_id})
            s.commit()
            job_id = job.id
        self._wake.set()
        return job_id

    # ------------------------------------------------------------------ internal helpers
    def _event(self, job_id: int, message: str) -> None:
        with self.sf() as s:
            j = s.get(AgentJob, job_id)
            if j is None:
                return
            ev = list(j.events_json or [])
            ev.append({"at": utcnow().isoformat(), "message": message[:500]})
            j.events_json = ev[-MAX_EVENTS:]
            s.commit()

    def _save_partial(self, job_id: int, stage: str, partial: dict[str, Any]) -> None:
        with self.sf() as s:
            j = s.get(AgentJob, job_id)
            cps = dict(j.checkpoints_json or {})
            entry = dict(cps.get(stage) or {})
            entry.update(state=entry.get("state", "in_progress"), partial=partial)
            cps[stage] = entry
            j.checkpoints_json = cps
            s.commit()

    def _save_partial_in(self, s: Session, job_id: int, stage: str, partial: dict[str, Any]) -> None:
        """Same as _save_partial but inside the caller's transaction, so progress and the work it describes commit together."""
        j = s.get(AgentJob, job_id)
        cps = dict(j.checkpoints_json or {})
        entry = dict(cps.get(stage) or {})
        entry.update(state=entry.get("state", "in_progress"), partial=partial)
        cps[stage] = entry
        j.checkpoints_json = cps

    def _transition(self, s: Session, job: AgentJob, new: str, **fields: Any) -> None:
        check_transition(job.status, new)
        job.status = new
        for k, v in fields.items():
            setattr(job, k, v)
        if new in TERMINAL_STATES:
            job.completed_at = utcnow()
        s.flush()

    def _next_stage_index(self, task: TaskType, cps: dict) -> int | None:
        for i, st in enumerate(task.stages):
            if (cps.get(st.name) or {}).get("state") != "completed":
                return i
        return None

    # ------------------------------------------------------------------ claim / execute
    # ------------------------------------------------------------------ claim / execute
    def _claim(self) -> int | None:
        """Atomically take the oldest runnable queued job and move it into its next stage's state."""
        if self.halted:
            return None
        now = utcnow()
        with self.sf() as s:
            with self._lock:
                running = set(self._running)
            q = (select(AgentJob).where(AgentJob.status == "queued", AgentJob.pause_requested.is_(False))
                 .where((AgentJob.next_attempt_at.is_(None)) | (AgentJob.next_attempt_at <= now))
                 .order_by(AgentJob.id).limit(20))
            for job in s.scalars(q):
                if job.id in running:
                    continue
                task = self.tasks.get(job.task_type)
                if task is None:
                    self._transition(s, job, "failed", error_json={
                        "stage": None, "type": "UnknownTask", "retryable": False,
                        "message": f"no handler is registered for task type {job.task_type!r}"})
                    s.commit()
                    continue
                idx = self._next_stage_index(task, job.checkpoints_json or {})
                state = task.stages[idx].state if idx is not None else "saving"
                res = s.execute(update(AgentJob).where(AgentJob.id == job.id, AgentJob.status == "queued")
                                .values(status=state, current_stage=task.stages[idx].name if idx is not None else job.current_stage,
                                        started_at=job.started_at or now, next_attempt_at=None, updated_at=now))
                s.commit()
                if res.rowcount != 1:      # another worker got it first
                    continue
                with self._lock:
                    self._running.add(job.id)
                return job.id
        return None

    def run_once(self) -> bool:
        """Claim and run one job to its next resting point (finished, parked, waiting or failed). False if none was runnable."""
        job_id = self._claim()
        if job_id is None:
            return False
        try:
            self._run_job(job_id)
        finally:
            with self._lock:
                self._running.discard(job_id)
        return True

    def run_until_idle(self, max_steps: int = 500) -> int:
        """Test/maintenance helper: run jobs synchronously until nothing is runnable right now."""
        n = 0
        while n < max_steps and self.run_once():
            n += 1
        return n

    def _add_event(self, job: AgentJob, message: str) -> None:
        ev = list(job.events_json or [])
        ev.append({"at": utcnow().isoformat(), "message": message[:500]})
        job.events_json = ev[-MAX_EVENTS:]

    def _finish_failed(self, job_id: int, exc: BaseException, stage_name: str | None, retryable: bool) -> None:
        with self.sf() as s:
            job = s.get(AgentJob, job_id)
            err = {"stage": stage_name, "type": type(exc).__name__, "message": str(exc)[:1000], "retryable": retryable,
                   "code": getattr(exc, "code", None)}
            if not isinstance(exc, ForgeError):
                log.exception("job %s crashed in stage %s", job_id, stage_name)
            self._transition(s, job, "failed", error_json=err)
            self._add_event(job, f"failed in '{stage_name}': {err['message']}")
            record_audit(s, actor_type="background_worker", actor_id=f"job:{job_id}", action="job.failed",
                         resource_type="agent_job", resource_id=job_id, operation={"stage": stage_name},
                         result={"error": err["message"], "type": err["type"]})
            s.commit()

    def _backoff(self, job_id: int, exc: RetryableError, stage_name: str) -> None:
        """Retryable external failure: requeue with exponential backoff until jobs.retry_limit is used up."""
        jc = self.cfg.jobs
        with self.sf() as s:
            job = s.get(AgentJob, job_id)
            if job.retry_count >= jc.retry_limit:
                pass
            else:
                n = job.retry_count + 1
                delay = exc.delay if exc.delay is not None else min(jc.retry_backoff_seconds * (2 ** (n - 1)), jc.max_backoff_seconds)
                self._transition(s, job, "queued", retry_count=n, next_attempt_at=utcnow() + timedelta(seconds=delay),
                                 error_json={"stage": stage_name, "type": type(exc).__name__, "message": str(exc)[:500],
                                             "retryable": True, "will_retry_in_seconds": delay})
                self._add_event(job, f"'{stage_name}' failed ({exc}); retry {n}/{jc.retry_limit} in {delay:g}s")
                s.commit()
                return
        self._finish_failed(job_id, exc, stage_name, retryable=True)

    def _run_job(self, job_id: int) -> None:
        while True:
            with self.sf() as s:
                job = s.get(AgentJob, job_id)
                if job is None or job.status in TERMINAL_STATES or job.status in ("queued", "paused", "awaiting_approval"):
                    return
                task = self.tasks[job.task_type]
                cps = dict(job.checkpoints_json or {})
                input_data = dict(job.input_json or {})
                if job.cancel_requested or self.halted:
                    self._transition(s, job, "cancelled", error_json={"message": "cancelled"})
                    self._add_event(job, "cancelled")
                    s.commit()
                    return
                if job.pause_requested:
                    self._transition(s, job, "paused")
                    self._add_event(job, "paused between stages")
                    s.commit()
                    return
                idx = self._next_stage_index(task, cps)
                if idx is not None and job.status != task.stages[idx].state:
                    self._transition(s, job, task.stages[idx].state, current_stage=task.stages[idx].name)
                    s.commit()
                results = {k: (v or {}).get("result") for k, v in cps.items() if (v or {}).get("state") == "completed"}
                partial = dict(((cps.get(task.stages[idx].name) or {}).get("partial")) or {}) if idx is not None else {}
            if idx is None:
                self._complete(job_id, task, input_data, results)
                return
            stage = task.stages[idx]
            ctx = JobContext(self, job_id, task, idx, input_data, results, partial)
            ctx.set_progress(0.0)
            try:
                with acting_as("background_worker", f"job:{job_id}"):
                    out = stage.fn(ctx)
            except Yield as y:
                with self.sf() as s:
                    job = s.get(AgentJob, job_id)
                    if job.status in ACTIVE_STATES:
                        self._transition(s, job, "queued", next_attempt_at=utcnow() + timedelta(seconds=y.delay or 0))
                        s.commit()
                return
            except AwaitApproval as aw:
                with self.sf() as s:
                    job = s.get(AgentJob, job_id)
                    ap = s.get(AgentApproval, aw.approval_id)
                    if ap is not None and ap.status != "pending":       # decided in the meantime: just run again
                        self._transition(s, job, "queued", next_attempt_at=None)
                    else:
                        self._transition(s, job, "awaiting_approval")
                        self._add_event(job, f"waiting for your approval: {ap.summary if ap else aw.approval_id}")
                    s.commit()
                return
            except JobCancelled as exc:
                self._on_cancelled(job_id, str(exc))
                return
            except RetryableError as exc:
                self._backoff(job_id, exc, stage.name)
                return
            except ApprovalRejected as exc:
                self._finish_failed(job_id, exc, stage.name, retryable=False)
                return
            except ForgeError as exc:
                self._finish_failed(job_id, exc, stage.name, retryable=False)
                return
            except Exception as exc:  # noqa: BLE001 - a stage bug must fail the job, not the worker
                self._finish_failed(job_id, exc, stage.name, retryable=False)
                return
            with self.sf() as s:                       # checkpoint: the stage is done and will not be repeated
                job = s.get(AgentJob, job_id)
                cps = dict(job.checkpoints_json or {})
                cps[stage.name] = {"state": "completed", "result": out or {}, "completed_at": utcnow().isoformat()}
                job.checkpoints_json = cps
                job.progress = round((idx + 1) / len(task.stages), 4)
                job.error_json = None
                self._add_event(job, f"stage '{stage.name}' completed")
                s.commit()

    def _complete(self, job_id: int, task: TaskType, input_data: dict, results: dict) -> None:
        ctx = JobContext(self, job_id, task, len(task.stages) - 1, input_data, results, {})
        try:
            with acting_as("background_worker", f"job:{job_id}"):
                result = task.build_result(ctx) if task.build_result else {"summary": "done", **{k: v for k, v in results.items()}}
        except Exception as exc:  # noqa: BLE001
            self._finish_failed(job_id, exc, "result", retryable=False)
            return
        with self.sf() as s:
            job = s.get(AgentJob, job_id)
            self._transition(s, job, "completed", result_json=to_jsonable(result), progress=1.0, error_json=None)
            self._add_event(job, "completed")
            record_audit(s, actor_type="background_worker", actor_id=f"job:{job_id}", action="job.completed",
                         resource_type="agent_job", resource_id=job_id, result={"summary": (result or {}).get("summary")})
            s.commit()

    def _on_cancelled(self, job_id: int, why: str) -> None:
        with self.sf() as s:
            job = s.get(AgentJob, job_id)
            if job.status not in TERMINAL_STATES:
                self._transition(s, job, "cancelled", error_json={"message": why or "cancelled"})
                self._add_event(job, "cancelled")
                record_audit(s, actor_type="background_worker", actor_id=f"job:{job_id}", action="job.cancelled",
                             resource_type="agent_job", resource_id=job_id)
            s.commit()

    # ------------------------------------------------------------------ queries
    def get(self, job_id: int, detail: bool = True) -> dict[str, Any]:
        with self.sf() as s:
            job = s.get(AgentJob, job_id)
            if job is None:
                raise NotFoundError("job not found")
            d = job_to_dict(job, detail=detail)
            d["pending_approvals"] = [approval_to_dict(a) for a in s.scalars(
                select(AgentApproval).where(AgentApproval.job_id == job_id, AgentApproval.status == "pending"))]
            if detail:
                d["children"] = [{"id": c.id, "status": c.status, "description": c.description, "progress": c.progress}
                                 for c in s.scalars(select(AgentJob).where(AgentJob.parent_job_id == job_id).order_by(AgentJob.id).limit(200))]
            return d

    def list(self, *, status: str | None = None, task_type: str | None = None, session_id: int | None = None,
             parent_job_id: int | None = None, top_level: bool = False, limit: int = 50, offset: int = 0) -> dict[str, Any]:
        from sqlalchemy import func
        with self.sf() as s:
            q = select(AgentJob)
            if status:
                q = q.where(AgentJob.status == status)
            if task_type:
                q = q.where(AgentJob.task_type == task_type)
            if session_id is not None:
                q = q.where(AgentJob.session_id == session_id)
            if parent_job_id is not None:
                q = q.where(AgentJob.parent_job_id == parent_job_id)
            if top_level:
                q = q.where(AgentJob.parent_job_id.is_(None))
            total = s.scalar(select(func.count()).select_from(q.subquery()))
            rows = s.scalars(q.order_by(AgentJob.id.desc()).limit(max(1, min(limit, 200))).offset(max(0, offset))).all()
            return {"total": total, "items": [job_to_dict(j) for j in rows]}

    def list_approvals(self, *, status: str | None = "pending", job_id: int | None = None, session_id: int | None = None,
                       limit: int = 100) -> list[dict[str, Any]]:
        with self.sf() as s:
            q = select(AgentApproval).order_by(AgentApproval.id.desc()).limit(limit)
            if status:
                q = q.where(AgentApproval.status == status)
            if job_id is not None:
                q = q.where(AgentApproval.job_id == job_id)
            if session_id is not None:
                q = q.where(AgentApproval.session_id == session_id)
            return [approval_to_dict(a) for a in s.scalars(q)]

    # ------------------------------------------------------------------ control: cancel / pause / resume / retry
    def cancel(self, job_id: int, reason: str = "cancelled by the user", actor: str = "user") -> dict[str, Any]:
        """Cancel a job and its unfinished children. A running job stops at its next checkpoint (and any external
        process it started is killed through the task's ``on_cancel`` hook)."""
        with self.sf() as s:
            job = s.get(AgentJob, job_id)
            if job is None:
                raise NotFoundError("job not found")
            if job.status in TERMINAL_STATES:
                raise InvalidOperationError(f"job {job_id} is already {job.status}")
            was = job.status
            task = self.tasks.get(job.task_type)
            job.cancel_requested = True
            if was in ("queued", "paused", "awaiting_approval"):
                self._transition(s, job, "cancelled", error_json={"message": reason})
                for ap in s.scalars(select(AgentApproval).where(AgentApproval.job_id == job_id, AgentApproval.status == "pending")):
                    ap.status, ap.decided_at, ap.decided_by, ap.decision_note = "expired", utcnow(), actor, reason
            self._add_event(job, f"cancel requested: {reason}")
            record_audit(s, actor_type="user" if actor == "user" else "ai_tool_call", actor_id=actor, action="job.cancel",
                         resource_type="agent_job", resource_id=job_id, operation={"reason": reason, "was": was})
            s.commit()
            snapshot = s.get(AgentJob, job_id)
            child_ids = list(s.scalars(select(AgentJob.id).where(AgentJob.parent_job_id == job_id,
                                                                  AgentJob.status.notin_(TERMINAL_STATES))))
            on_cancel = task.on_cancel if task else None
        if on_cancel is not None:
            try:
                on_cancel(self, snapshot)
            except Exception:  # noqa: BLE001
                log.exception("on_cancel hook for job %s failed", job_id)
        for cid in child_ids:
            try:
                self.cancel(cid, reason=f"parent job {job_id} was cancelled", actor=actor)
            except (InvalidOperationError, NotFoundError):
                pass
        self._wake.set()
        return self.get(job_id)

    def pause(self, job_id: int) -> dict[str, Any]:
        with self.sf() as s:
            job = s.get(AgentJob, job_id)
            if job is None:
                raise NotFoundError("job not found")
            if job.status in TERMINAL_STATES or job.status == "paused":
                raise InvalidOperationError(f"job {job_id} is {job.status}; it cannot be paused")
            job.pause_requested = True
            if job.status in ("queued", "awaiting_approval"):
                self._transition(s, job, "paused")
            self._add_event(job, "pause requested")
            record_audit(s, actor_type="user", action="job.pause", resource_type="agent_job", resource_id=job_id)
            s.commit()
        return self.get(job_id)

    def resume(self, job_id: int) -> dict[str, Any]:
        with self.sf() as s:
            job = s.get(AgentJob, job_id)
            if job is None:
                raise NotFoundError("job not found")
            if self.halted:
                raise PermissionDeniedError("Agent execution is halted (emergency stop). Resume it first.")
            if job.status == "paused":
                job.pause_requested = False
                self._transition(s, job, "queued", next_attempt_at=None)
            elif job.pause_requested and job.status not in TERMINAL_STATES:
                job.pause_requested = False        # pause requested but not yet taken effect
            else:
                raise InvalidOperationError(f"job {job_id} is {job.status}, not paused")
            self._add_event(job, "resumed")
            record_audit(s, actor_type="user", action="job.resume", resource_type="agent_job", resource_id=job_id)
            s.commit()
        self._wake.set()
        return self.get(job_id)

    def retry(self, job_id: int, *, fresh: bool = False) -> dict[str, Any]:
        """Retry a failed (or cancelled-by-halt) job. Completed stages are kept, so it resumes where it stopped."""
        with self.sf() as s:
            job = s.get(AgentJob, job_id)
            if job is None:
                raise NotFoundError("job not found")
            if self.halted:
                raise PermissionDeniedError("Agent execution is halted (emergency stop). Resume it first.")
            if job.status != "failed":
                raise InvalidOperationError(f"only a failed job can be retried; job {job_id} is {job.status}")
            if job.task_type not in self.tasks:
                raise InvalidOperationError(f"unknown task type {job.task_type!r}")
            if fresh:
                job.checkpoints_json = {}
            job.cancel_requested = False
            job.pause_requested = False
            self._transition(s, job, "queued", retry_count=job.retry_count + 1, next_attempt_at=None, completed_at=None)
            self._add_event(job, "retry requested by the user" + (" (from the start)" if fresh else ""))
            record_audit(s, actor_type="user", action="job.retry", resource_type="agent_job", resource_id=job_id,
                         operation={"fresh": fresh})
            s.commit()
        self._wake.set()
        return self.get(job_id)

    # ------------------------------------------------------------------ approvals
    def decide_approval(self, approval_id: int, approve: bool, note: str | None = None, decided_by: str = "user") -> dict[str, Any]:
        with self.sf() as s:
            ap = s.get(AgentApproval, approval_id)
            if ap is None:
                raise NotFoundError("approval not found")
            if ap.status != "pending":
                raise InvalidOperationError(f"this approval was already {ap.status}")
            ap.status = "approved" if approve else "rejected"
            ap.decided_at, ap.decided_by, ap.decision_note = utcnow(), decided_by, note
            if ap.job_id is not None:
                job = s.get(AgentJob, ap.job_id)
                if job is not None and job.status == "awaiting_approval":
                    self._transition(s, job, "queued", next_attempt_at=None)
                    self._add_event(job, f"approval {'granted' if approve else 'refused'}: {ap.summary[:200]}")
            record_audit(s, actor_type="user", actor_id=decided_by, action="approval.decide", resource_type="approval",
                         resource_id=ap.id, operation={"action": ap.action, "approve": approve, "job_id": ap.job_id},
                         result={"note": note})
            s.commit()
            out = approval_to_dict(ap)
        self._wake.set()
        return out

    # ------------------------------------------------------------------ recovery and emergency stop
    def recover(self) -> dict[str, int]:
        """Startup: jobs that were mid-stage when the process died are resumed (or failed if that stage is unsafe to repeat)."""
        resumed = failed = 0
        with self.sf() as s:
            for job in s.scalars(select(AgentJob).where(AgentJob.status.in_(ACTIVE_STATES))):
                task = self.tasks.get(job.task_type)
                stage = next((st for st in (task.stages if task else []) if st.name == job.current_stage), None)
                ev = list(job.events_json or [])
                if stage is not None and stage.rerun_safe:
                    self._transition(s, job, "queued", next_attempt_at=None)
                    ev.append({"at": utcnow().isoformat(), "message": f"Forge restarted during '{job.current_stage}'; resuming it"})
                    resumed += 1
                else:
                    self._transition(s, job, "failed", error_json={
                        "stage": job.current_stage, "type": "Interrupted", "retryable": False,
                        "message": "Forge stopped while a non-repeatable stage was running; check the outcome before starting again"})
                    ev.append({"at": utcnow().isoformat(), "message": "interrupted by a restart in a non-repeatable stage"})
                    failed += 1
                job.events_json = ev[-MAX_EVENTS:]
            s.commit()
        return {"resumed": resumed, "failed": failed}

    def emergency_stop(self, reason: str = "emergency stop") -> dict[str, Any]:
        """Stop everything: no new work, cancel every unfinished job, reject open approvals, kill slicers/scans/syncs."""
        self._set_halt(True, reason)
        cancelled = 0
        with self.sf() as s:
            pending_before = len(list(s.scalars(select(AgentApproval.id).where(AgentApproval.status == "pending"))))
        with self.sf() as s:
            ids = list(s.scalars(select(AgentJob.id).where(AgentJob.status.notin_(TERMINAL_STATES))))
        for jid in ids:
            try:
                self.cancel(jid, reason=reason)
                cancelled += 1
            except (InvalidOperationError, NotFoundError):
                pass
        with self.sf() as s:
            rejected = pending_before
            for ap in s.scalars(select(AgentApproval).where(AgentApproval.status == "pending")):    # any not tied to a live job
                ap.status, ap.decided_at, ap.decision_note, ap.decided_by = "expired", utcnow(), reason, "emergency_stop"
            s.commit()
        killed = {}
        if self.runtime is not None and hasattr(self.runtime, "stop_external_processes"):
            killed = self.runtime.stop_external_processes()
        return {"halted": True, "jobs_cancelled": cancelled, "approvals_expired": rejected, "external": killed}

    def resume_after_stop(self) -> dict[str, Any]:
        self._set_halt(False, None)
        self._wake.set()
        return {"halted": False}

    # ------------------------------------------------------------------ worker threads
    def start(self) -> None:
        if self._threads:
            return
        self._stop.clear()
        for i in range(max(1, self.cfg.jobs.worker_threads)):
            t = threading.Thread(target=self._worker, name=f"forge-job-{i}", daemon=True)
            t.start()
            self._threads.append(t)

    def stop(self, timeout: float = 10.0) -> None:
        self._stop.set()
        self._wake.set()
        for t in self._threads:
            t.join(timeout=timeout)
        self._threads.clear()

    def _worker(self) -> None:
        while not self._stop.is_set():
            try:
                did = self.run_once()
                if did:
                    notify.notify()
            except Exception:  # noqa: BLE001 - the worker must survive anything a single job does
                log.exception("job worker error")
                did = False
            if not did:
                self._wake.wait(timeout=self.cfg.jobs.poll_interval_seconds)
                self._wake.clear()

    def wait_for(self, job_id: int, timeout: float = 30.0, until: tuple[str, ...] = TERMINAL_STATES) -> dict[str, Any]:
        end = time.time() + timeout
        while time.time() < end:
            j = self.get(job_id)
            if j["status"] in until:
                return j
            time.sleep(0.05)
        return self.get(job_id)


# ----------------------------------------------------------------------------- serialisation

def job_to_dict(j: AgentJob, detail: bool = False) -> dict[str, Any]:
    d = {"id": j.id, "parent_job_id": j.parent_job_id, "session_id": j.session_id, "task_type": j.task_type,
         "description": j.description, "status": j.status, "current_stage": j.current_stage, "progress": j.progress,
         "retry_count": j.retry_count, "origin": j.origin, "created_at": j.created_at, "started_at": j.started_at,
         "completed_at": j.completed_at, "updated_at": j.updated_at, "next_attempt_at": j.next_attempt_at,
         "cancel_requested": j.cancel_requested, "pause_requested": j.pause_requested,
         "error": j.error_json, "result": j.result_json}
    if detail:
        d.update(input=j.input_json, checkpoints=j.checkpoints_json or {}, events=j.events_json or [],
                 fingerprint=j.fingerprint)
    return d


def approval_to_dict(a: AgentApproval) -> dict[str, Any]:
    return {"id": a.id, "job_id": a.job_id, "session_id": a.session_id, "tool_call_id": a.tool_call_id, "action": a.action,
            "summary": a.summary, "details": a.details_json, "status": a.status, "requested_at": a.requested_at,
            "decided_at": a.decided_at, "decided_by": a.decided_by, "decision_note": a.decision_note}
