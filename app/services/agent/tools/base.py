"""Tool framework: explicit input schemas, permission levels, structured results (spec 13.5, 13.6).

The model may *request* an operation; the backend decides. A tool call goes through, in this order:
  known tool -> arguments validate against the tool's schema -> permission level (automatic / approval / disabled,
  never below the tool's built-in floor) -> optional per-call escalation -> execute -> structured result -> audit.
"""
from __future__ import annotations

import logging
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session

from app.core.config import AppConfig
from app.core.exceptions import ForgeError

log = logging.getLogger("forge.tools")
Level = Literal["automatic", "approval", "disabled"]
_RANK = {"automatic": 0, "approval": 1, "disabled": 2}


class ToolError(ForgeError):
    """An expected, reportable tool failure. The message goes back to the model so it can correct itself."""

    code = "tool_error"


@dataclass
class ToolContext:
    cfg: AppConfig
    rt: Any                       # AgentRuntime
    session_id: int | None
    job_id: int | None
    actor_id: str

    @contextmanager
    def db(self) -> Iterator[Session]:
        with self.rt.sf() as s:
            yield s


@dataclass
class ToolSpec:
    name: str
    description: str
    input_model: type[BaseModel]
    fn: Callable[[ToolContext, Any], Any]
    category: str
    default_level: Level = "automatic"
    min_level: Level = "automatic"          # configuration cannot lower the level below this
    escalate: Callable[[ToolContext, Any], str | None] | None = None   # reason => needs approval for this call
    summarise: Callable[[Any], str] | None = None                      # approval prompt text
    external_text: bool = False             # result contains text from files/Shopify (untrusted)
    mutates: bool = False

    def schema(self) -> dict[str, Any]:
        params = self.input_model.model_json_schema()
        params.pop("title", None)
        for prop in params.get("properties", {}).values():
            prop.pop("title", None)
        return {"type": "function", "function": {"name": self.name, "description": self.description, "parameters": params}}


def effective_level(spec: ToolSpec, cfg: AppConfig) -> Level:
    configured = cfg.agent.permissions.get(spec.name)
    level: Level = configured or spec.default_level
    if level != "disabled" and _RANK[level] < _RANK[spec.min_level]:
        level = spec.min_level                # e.g. file organisation can never be set to automatic
    return level


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> ToolSpec:
        if spec.name in self._tools:
            raise ValueError(f"duplicate tool {spec.name}")
        self._tools[spec.name] = spec
        return spec

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return sorted(self._tools)

    def specs(self) -> list[ToolSpec]:
        return [self._tools[n] for n in sorted(self._tools)]

    def schemas(self, cfg: AppConfig) -> list[dict[str, Any]]:
        """Only tools that are not disabled are offered to the model."""
        return [t.schema() for t in self.specs() if effective_level(t, cfg) != "disabled"]

    def validate_args(self, spec: ToolSpec, raw: dict[str, Any]) -> BaseModel:
        # A mistyped argument must not be silently dropped (a lost filter or "dry_run" changes what the call does).
        unknown = sorted(set(raw) - set(spec.input_model.model_fields))
        if unknown:
            allowed = ", ".join(spec.input_model.model_fields) or "none"
            raise ToolError(f"invalid arguments for {spec.name}: unknown argument(s) {', '.join(unknown)}. Allowed: {allowed}")
        try:
            return spec.input_model.model_validate(raw)
        except ValidationError as exc:
            problems = "; ".join(f"{'.'.join(str(p) for p in e['loc']) or 'arguments'}: {e['msg']}" for e in exc.errors()[:6])
            raise ToolError(f"invalid arguments for {spec.name}: {problems}") from exc


def tool(registry: ToolRegistry, name: str, description: str, input_model: type[BaseModel], category: str, **kw: Any):
    def deco(fn: Callable[[ToolContext, Any], Any]) -> Callable[[ToolContext, Any], Any]:
        registry.register(ToolSpec(name=name, description=description, input_model=input_model, fn=fn, category=category, **kw))
        return fn
    return deco


def http_to_tool_error(exc: HTTPException) -> ToolError:
    return ToolError(str(exc.detail))


def _with_route_defaults(fn: Callable[..., Any], args: tuple, kwargs: dict[str, Any]) -> dict[str, Any]:
    """A route function called directly keeps FastAPI's `Query(...)` / `Body(...)` marker objects as the value of every parameter the caller leaves out
    (so a parameter added to a route later made the agent's tool crash, e.g. `'Query' object has no attribute 'strip'`). Fill each omitted parameter
    with the marker's real default. `Depends(...)` parameters are left alone: callers pass `db` themselves."""
    import inspect
    from fastapi.params import Depends, Param
    out = dict(kwargs)
    try:
        params = list(inspect.signature(fn).parameters.values())
    except (TypeError, ValueError):
        return out
    for p in params[len(args):]:
        if p.name in out or not isinstance(p.default, Param) or isinstance(p.default, Depends):
            continue
        d = p.default.default
        out[p.name] = None if d is Ellipsis or type(d).__name__ == "PydanticUndefinedType" else d
    return out


def call_route(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Reuse an existing route function as a service; translate its HTTP errors into ToolError."""
    try:
        return fn(*args, **_with_route_defaults(fn, args, kwargs))
    except HTTPException as exc:
        raise http_to_tool_error(exc) from exc


class NoArgs(BaseModel):
    pass
