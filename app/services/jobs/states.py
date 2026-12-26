"""Job states and the explicit transition table (spec 14.2). A job can only move along an edge listed here."""
from __future__ import annotations

from app.core.exceptions import InvalidOperationError
from app.models.agent import ACTIVE_STATES, JOB_STATES, TERMINAL_STATES

_ACTIVE = frozenset(ACTIVE_STATES)

TRANSITIONS: dict[str, frozenset[str]] = {
    # waiting to be picked up: starts a stage, or is stopped from outside
    "queued": _ACTIVE | {"cancelled", "paused", "failed"},
    # running a stage: moves to the next stage, parks itself (yield / retry backoff -> queued), or ends
    **{s: (_ACTIVE - {s}) | {"queued", "awaiting_approval", "completed", "failed", "cancelled", "paused"} for s in _ACTIVE},
    "awaiting_approval": frozenset({"queued", "cancelled", "failed"}),
    "paused": frozenset({"queued", "cancelled"}),
    "failed": frozenset({"queued"}),      # retry
    "completed": frozenset(),
    "cancelled": frozenset(),
}
assert set(TRANSITIONS) == set(JOB_STATES)  # every state is covered


class InvalidTransition(InvalidOperationError):
    code = "invalid_transition"


def can_transition(old: str, new: str) -> bool:
    return new in TRANSITIONS.get(old, frozenset())


def check_transition(old: str, new: str) -> None:
    if old not in TRANSITIONS:
        raise InvalidTransition(f"unknown job state {old!r}")
    if new not in TRANSITIONS:
        raise InvalidTransition(f"unknown job state {new!r}")
    if new not in TRANSITIONS[old]:
        raise InvalidTransition(f"a job cannot move from {old} to {new}")


def is_terminal(state: str) -> bool:
    return state in TERMINAL_STATES
