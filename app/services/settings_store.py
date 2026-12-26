"""Editable settings (spec Phase 7). A deliberately small, safe subset of config.yaml can be changed from the UI.

Overrides live in the database (``agent_memory`` keys ``settings.override.<section>``) so config.yaml, with its comments,
is never rewritten, and they are applied in place over the loaded configuration at start-up and on every save.

NOT editable here, on purpose: filesystem roots (where Forge may read and write), slicer executables (what Forge may run),
Shopify credentials and the database path. Those decide what the application can touch; change them in config.yaml / .env.
"""
from __future__ import annotations

from typing import Any

from pydantic import ValidationError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import AppConfig
from app.core.exceptions import InvalidOperationError, NotFoundError
from app.models.agent import AgentMemory
from app.models.audit_log import record_audit

PREFIX = "settings.override."

# section -> fields that may be edited (everything else in the section is read-only here)
EDITABLE: dict[str, set[str]] = {
    "production": {"currency", "electricity_tariff_per_kwh", "default_machine_cost_per_hour", "default_power_w", "labour_rate_per_hour",
                   "labour_minutes_per_print", "consumables_per_print", "consumables_per_hour", "packaging_per_unit",
                   "waste_allowance_fraction", "failed_print_allowance_fraction", "slicer_mapping_confirmed",
                   "power_table", "power_mode", "power_hard_w", "power_percent", "energy_error_margin", "filament_error_margin",
                   "fallback_spool_price", "fallback_spool_weight_g"},
    "agent": {"enabled", "permissions", "bulk_approval_threshold", "history_messages", "max_tool_result_chars",
              "max_consecutive_tool_errors", "max_repeated_calls", "probe_ttl_hours", "require_tool_calling_probe"},
    "ai": {"base_url", "model", "temperature", "keep_alive", "timeout", "max_tool_iterations", "num_ctx"},
    "matching": {"weights", "vision", "high_threshold", "review_threshold", "low_threshold", "similarity_floor",
                 "max_suggestions_per_product", "extra_ignore_tokens", "auto_confirm_enabled", "auto_confirm_margin",
                 "weight_min_other_points", "weight_tolerance", "weight_assumed_density_g_cm3", "weight_infill_min_fraction",
                 "assume_mesh_units"},
    "export": {"share_dir"},
    "slicing": {"engine", "unknown_origin_first", "fallback_to_other_engine", "use_switch_rule", "switch_rule", "per_plate", "use_original_3mf",
                "orca_auto_value_fixes"},
    "jobs": {"retry_limit", "retry_backoff_seconds", "max_backoff_seconds", "slice_timeout_seconds", "yield_poll_seconds"},
}


_PROBE = AppConfig()   # only used to read field definitions


def snapshot(cfg: AppConfig) -> dict[str, Any]:
    """The configuration as loaded from file/env, taken before any override is applied (used by reset)."""
    return {name: getattr(cfg, name).model_copy(deep=True) for name in EDITABLE}


# Nested parts of a section that may be edited. image_allowed_hosts (where Forge downloads images from) and the file-size
# render limits stay in config.yaml: they decide what the application may fetch and read.
NESTED_EDITABLE: dict[tuple[str, str], set[str] | None] = {
    ("matching", "weights"): None,    # None = every weight
    ("matching", "vision"): {"enabled", "model", "shortlist_size", "run_asset_limit", "thumbnail_px"},
}


def _deep_merge(base: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in values.items():
        out[k] = _deep_merge(base[k], v) if isinstance(v, dict) and isinstance(base.get(k), dict) and k in ("weights", "vision") else v
    return out


def _apply(cfg: AppConfig, section: str, values: dict[str, Any]) -> None:
    current = getattr(cfg, section)
    try:
        new = type(current).model_validate(_deep_merge(current.model_dump(), values))
    except ValidationError as exc:
        msgs = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
        raise InvalidOperationError(f"invalid {section} settings: {msgs}") from exc
    for name in type(current).model_fields:
        setattr(current, name, getattr(new, name))


def _check(section: str, values: dict[str, Any]) -> None:
    if section not in EDITABLE:
        raise NotFoundError(f"settings section {section!r} is not editable here. Editable: {', '.join(sorted(EDITABLE))}")
    bad = sorted(set(values) - EDITABLE[section])
    for (sec, key), allowed in NESTED_EDITABLE.items():
        if sec == section and key in values:
            if not isinstance(values[key], dict):
                raise InvalidOperationError(f"{section}.{key} must be an object")
            extra = sorted(set(values[key]) - (allowed if allowed is not None else set(type(getattr(_PROBE, section)).model_fields[key].annotation.model_fields)))
            if extra:
                raise InvalidOperationError(f"{section}.{key}.{', '.join(extra)} cannot be changed from the UI (edit config.yaml)")
            if key == "weights" and any(not isinstance(v, (int, float)) or isinstance(v, bool) or v < 0 for v in values[key].values()):
                raise InvalidOperationError("matching weights must be numbers >= 0")
    if bad:
        raise InvalidOperationError(f"{section}.{', '.join(bad)} cannot be changed from the UI (edit config.yaml). "
                                    f"Editable: {', '.join(sorted(EDITABLE[section]))}")


def load_overrides(s: Session) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for row in s.query(AgentMemory).filter(AgentMemory.key.like(PREFIX + "%")):
        out[row.key[len(PREFIX):]] = dict(row.value_json or {})
    return out


def apply_overrides(cfg: AppConfig, sf: sessionmaker) -> list[str]:
    """Start-up: apply saved overrides. A stored value that no longer validates is skipped, not fatal."""
    applied = []
    with sf() as s:
        for section, values in load_overrides(s).items():
            try:
                _check(section, values)
                _apply(cfg, section, values)
                applied.append(section)
            except (InvalidOperationError, NotFoundError):
                continue
    return applied


def update_section(cfg: AppConfig, s: Session, section: str, values: dict[str, Any], actor: str = "user") -> dict[str, Any]:
    _check(section, values)
    _apply(cfg, section, values)                      # validates before anything is stored
    row = s.get(AgentMemory, PREFIX + section)
    merged = _deep_merge(dict(row.value_json) if row else {}, values)
    if row is None:
        s.add(AgentMemory(key=PREFIX + section, value_json=merged))
    else:
        row.value_json = merged
    record_audit(s, actor_type="user", actor_id=actor, action="settings.update", resource_type="settings", resource_id=section,
                 operation={"values": {k: ("<set>" if "key" in k or "token" in k else v) for k, v in values.items()}})
    return merged


def reset_section(cfg: AppConfig, s: Session, base: dict[str, Any], section: str) -> None:
    _check(section, {})
    original = base[section]
    current = getattr(cfg, section)
    for name in type(current).model_fields:
        setattr(current, name, getattr(original, name))
    row = s.get(AgentMemory, PREFIX + section)
    if row is not None:
        s.delete(row)
    record_audit(s, actor_type="user", action="settings.reset", resource_type="settings", resource_id=section)
