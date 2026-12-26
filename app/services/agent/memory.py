"""Persistent agent memory (spec 13.4): preferences the agent may read and set, through a small allow-listed vocabulary.

This is deliberately *not* a free-form notes store: free text from a model would become tomorrow's prompt text. Every key
has a validator, and defaults are re-validated against the database when used (a deleted printer is dropped, not trusted).
"""
from __future__ import annotations

from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import InvalidOperationError
from app.models.agent import AgentMemory
from app.models.audit_log import record_audit
from app.models.production import Filament, Printer
from app.models.slicing import SLICERS, SlicerProfile

MODEL_KEY = "ai.selected_model"
PROBE_PREFIX = "ai.tool_probe."


def _int_exists(model: type, label: str) -> Callable[[Session, Any], int]:
    def check(s: Session, v: Any) -> int:
        if isinstance(v, bool) or not isinstance(v, int) or s.get(model, v) is None:
            raise InvalidOperationError(f"{label} {v!r} does not exist")
        return v
    return check


def _int_list_exists(model: type, label: str) -> Callable[[Session, Any], list[int]]:
    one = _int_exists(model, label)

    def check(s: Session, v: Any) -> list[int]:
        if not isinstance(v, list) or len(v) > 8:
            raise InvalidOperationError(f"{label} list must be a list of at most 8 ids")
        return [one(s, i) for i in v]
    return check


def _slicer(s: Session, v: Any) -> str:
    if v not in SLICERS:
        raise InvalidOperationError(f"slicer must be one of {', '.join(SLICERS)}")
    return v


PREFERENCE_KEYS: dict[str, tuple[str, Callable[[Session, Any], Any]]] = {
    "default_printer_id": ("Printer to use when none is named", _int_exists(Printer, "printer")),
    "default_filament_ids": ("Filament ids (one per slicer slot, in order) to use when none are named",
                             _int_list_exists(Filament, "filament")),
    "default_slicer": ("orcaslicer or bambu_studio", _slicer),
    "default_profile_ids": ("Registered slicer profile ids (machine/process/filament) to use when none are named",
                            _int_list_exists(SlicerProfile, "profile")),
}


def get_preferences(s: Session) -> dict[str, Any]:
    rows = {r.key: r.value_json for r in s.scalars(select(AgentMemory).where(AgentMemory.key.in_(list(PREFERENCE_KEYS))))}
    out: dict[str, Any] = {}
    for key, (_, check) in PREFERENCE_KEYS.items():
        if key in rows:
            try:
                out[key] = check(s, rows[key])      # drop stale values (e.g. a printer that no longer exists)
            except InvalidOperationError:
                continue
    return out


def set_preference(s: Session, key: str, value: Any, actor: str = "user") -> Any:
    if key not in PREFERENCE_KEYS:
        raise InvalidOperationError(f"unknown preference {key!r}. Allowed: {', '.join(PREFERENCE_KEYS)}")
    clean = PREFERENCE_KEYS[key][1](s, value)
    row = s.get(AgentMemory, key)
    if row is None:
        s.add(AgentMemory(key=key, value_json=clean))
    else:
        row.value_json = clean
    record_audit(s, actor_type="user", actor_id=actor, action="agent.preference_set", resource_type="preference",
                 resource_id=key, operation={"value": clean})
    return clean


def clear_preference(s: Session, key: str, actor: str = "user") -> None:
    if key not in PREFERENCE_KEYS:
        raise InvalidOperationError(f"unknown preference {key!r}")
    row = s.get(AgentMemory, key)
    if row is not None:
        s.delete(row)
        record_audit(s, actor_type="user", actor_id=actor, action="agent.preference_clear", resource_type="preference", resource_id=key)


def selected_model(s: Session, default: str) -> str:
    row = s.get(AgentMemory, MODEL_KEY)
    return (row.value_json or {}).get("model") or default if row else default


def set_selected_model(s: Session, model: str) -> None:
    row = s.get(AgentMemory, MODEL_KEY)
    if row is None:
        s.add(AgentMemory(key=MODEL_KEY, value_json={"model": model}))
    else:
        row.value_json = {"model": model}
    record_audit(s, actor_type="user", action="agent.model_select", operation={"model": model})


def get_probe(s: Session, model: str) -> dict[str, Any] | None:
    row = s.get(AgentMemory, PROBE_PREFIX + model)
    return dict(row.value_json) if row else None


def save_probe(s: Session, model: str, result: dict[str, Any], at_iso: str) -> None:
    payload = {**result, "at": at_iso}
    row = s.get(AgentMemory, PROBE_PREFIX + model)
    if row is None:
        s.add(AgentMemory(key=PROBE_PREFIX + model, value_json=payload))
    else:
        row.value_json = payload
