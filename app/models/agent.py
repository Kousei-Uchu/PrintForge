"""Agent sessions, messages, tool-call history, approvals, persistent memory and the job queue (spec 13-15.11, 14).

The job queue table is called `agent_jobs` as in the spec (15.11). It holds every substantial operation, not only
those the agent starts: a user can enqueue the same task types from the Jobs page.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Boolean, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, UTCDateTime, utcnow

JOB_STATES = (
    "queued", "discovering", "matching", "awaiting_approval", "preparing", "slicing", "validating",
    "calculating", "saving", "syncing", "completed", "failed", "cancelled", "paused",
)
ACTIVE_STATES = ("discovering", "matching", "preparing", "slicing", "validating", "calculating", "saving", "syncing")
TERMINAL_STATES = ("completed", "failed", "cancelled")


class AgentSession(Base):
    """A conversation. Short-lived context only: authoritative state lives in the production tables."""

    __tablename__ = "agent_sessions"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(200), default="New conversation")
    model: Mapped[str | None] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class AgentMessage(Base):
    __tablename__ = "agent_messages"
    __table_args__ = (Index("ix_agent_messages_session_seq", "session_id", "id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("agent_sessions.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(12))  # user | assistant | tool | system_note
    content: Mapped[str] = mapped_column(Text, default="")
    tool_calls_json: Mapped[list | None] = mapped_column(JSON)   # assistant: the calls the model requested
    tool_name: Mapped[str | None] = mapped_column(String(64))    # tool: which tool this answers
    tool_call_row_id: Mapped[int | None] = mapped_column(ForeignKey("agent_tool_calls.id", ondelete="SET NULL"), index=True)
    job_id: Mapped[int | None] = mapped_column(Integer)          # the agent_run job that produced it
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class AgentJob(Base):
    __tablename__ = "agent_jobs"
    __table_args__ = (Index("ix_agent_jobs_queue", "status", "next_attempt_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    parent_job_id: Mapped[int | None] = mapped_column(ForeignKey("agent_jobs.id", ondelete="SET NULL"), index=True)
    session_id: Mapped[int | None] = mapped_column(ForeignKey("agent_sessions.id", ondelete="SET NULL"), index=True)
    task_type: Mapped[str] = mapped_column(String(48), index=True)
    description: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="queued", index=True)
    current_stage: Mapped[str | None] = mapped_column(String(48))
    progress: Mapped[float] = mapped_column(Float, default=0.0)  # 0..1
    input_json: Mapped[dict | None] = mapped_column(JSON)
    result_json: Mapped[dict | None] = mapped_column(JSON)
    error_json: Mapped[dict | None] = mapped_column(JSON)
    retry_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)
    # Beyond the spec's columns: what resuming, scheduling and control need.
    checkpoints_json: Mapped[dict | None] = mapped_column(JSON)  # {stage: {state, result, partial, completed_at}}
    fingerprint: Mapped[str | None] = mapped_column(String(64), index=True)
    next_attempt_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    pause_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    origin: Mapped[str] = mapped_column(String(24), default="user")  # user | ai_tool_call | background_worker
    events_json: Mapped[list | None] = mapped_column(JSON)           # short human-readable log (capped)


class AgentToolCall(Base):
    """Every tool the model asked for, with the decision about it and its outcome (execution history, spec 16.4)."""

    __tablename__ = "agent_tool_calls"

    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[int | None] = mapped_column(ForeignKey("agent_sessions.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[int | None] = mapped_column(ForeignKey("agent_jobs.id", ondelete="SET NULL"), index=True)
    iteration: Mapped[int] = mapped_column(Integer, default=0)
    tool_name: Mapped[str] = mapped_column(String(64), index=True)
    arguments_json: Mapped[dict | None] = mapped_column(JSON)
    # pending_approval | approved | rejected | running | succeeded | failed | denied | skipped | cancelled
    status: Mapped[str] = mapped_column(String(20), index=True)
    approval_level: Mapped[str | None] = mapped_column(String(12))
    result_json: Mapped[dict | None] = mapped_column(JSON)
    error_text: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class AgentApproval(Base):
    __tablename__ = "agent_approvals"

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[int | None] = mapped_column(ForeignKey("agent_jobs.id", ondelete="CASCADE"), index=True)
    session_id: Mapped[int | None] = mapped_column(ForeignKey("agent_sessions.id", ondelete="CASCADE"), index=True)
    tool_call_id: Mapped[int | None] = mapped_column(ForeignKey("agent_tool_calls.id", ondelete="SET NULL"))
    key: Mapped[str] = mapped_column(String(64))              # idempotency key within a job
    action: Mapped[str] = mapped_column(String(64))
    summary: Mapped[str] = mapped_column(Text)
    details_json: Mapped[dict | None] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(12), default="pending", index=True)  # pending|approved|rejected|expired
    requested_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    decided_by: Mapped[str | None] = mapped_column(String(64))
    decision_note: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (Index("ix_agent_approvals_job_key", "job_id", "key"),)


class AgentMemory(Base):
    """Persistent preferences and flags (spec 13.4). Small key/value store with an allow-listed vocabulary."""

    __tablename__ = "agent_memory"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value_json: Mapped[Any] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)
