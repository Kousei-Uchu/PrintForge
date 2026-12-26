"""Audit log (spec 15.12 / 17.5)."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from typing import Any, Iterator

from sqlalchemy import JSON, String
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.core.database import Base, UTCDateTime, utcnow

ACTOR_TYPES = ("user", "ai_tool_call", "background_worker", "external_sync")

# Spec 17.5: every audit row says whether it came from a user, an AI tool call, a background worker or an external sync.
# Services written before the agent existed record "user"; inside `acting_as(...)` the origin is overridden so the
# same service code is attributed correctly when the agent or a job worker calls it. Context-local, so it is
# per-thread and per-request and cannot leak between concurrent jobs.
_ACTOR: ContextVar[tuple[str, str | None] | None] = ContextVar("forge_audit_actor", default=None)


@contextmanager
def acting_as(actor_type: str, actor_id: str | None = None) -> Iterator[None]:
    if actor_type not in ACTOR_TYPES:
        raise ValueError(f"Unknown actor_type {actor_type!r}")
    token = _ACTOR.set((actor_type, actor_id))
    try:
        yield
    finally:
        _ACTOR.reset(token)


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    actor_type: Mapped[str] = mapped_column(String(24), index=True)
    actor_id: Mapped[str | None] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(64), index=True)
    resource_type: Mapped[str | None] = mapped_column(String(32))
    resource_id: Mapped[str | None] = mapped_column(String(64))
    operation_json: Mapped[dict | None] = mapped_column(JSON)
    result_json: Mapped[dict | None] = mapped_column(JSON)
    timestamp: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)


def record_audit(
    session: Session,
    *,
    actor_type: str,
    action: str,
    actor_id: str | None = None,
    resource_type: str | None = None,
    resource_id: str | int | None = None,
    operation: dict[str, Any] | None = None,
    result: dict[str, Any] | None = None,
) -> None:
    """Add an audit row to the session (caller commits, so it shares the caller's transaction)."""
    if actor_type not in ACTOR_TYPES:
        raise ValueError(f"Unknown actor_type {actor_type!r}")
    override = _ACTOR.get()
    if override is not None:
        actor_type, actor_id = override[0], override[1] or actor_id
    session.add(
        AuditLog(
            actor_type=actor_type,
            actor_id=actor_id,
            action=action,
            resource_type=resource_type,
            resource_id=None if resource_id is None else str(resource_id),
            operation_json=operation,
            result_json=result,
        )
    )
