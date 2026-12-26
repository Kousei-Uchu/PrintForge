"""Ollama native chat client (synchronous; jobs run in worker threads).

Request/response shapes follow Ollama's documented ``POST /api/chat``: ``model``, ``messages`` (roles system / user /
assistant / tool; assistant messages may carry ``tool_calls`` whose ``function.arguments`` is an object; tool results are
``{"role": "tool", "tool_name": ..., "content": ...}``), ``tools`` (JSON-schema function definitions), ``stream``,
``keep_alive`` and ``options`` (``temperature``, ``num_ctx``). ``GET /api/tags`` lists installed models.
Connection failures and server errors raise ``RetryableError`` so the job engine retries them with backoff; a 4xx
(for example "model does not support tools") is a deterministic failure and says so.
"""
from __future__ import annotations

import json
import logging
import secrets
from typing import Any

import httpx

from app.core.config import AIConfig
from app.core.exceptions import ForgeError
from app.services.jobs.engine import RetryableError

log = logging.getLogger("forge.ollama")


class OllamaError(ForgeError):
    code = "ollama_error"


class ModelOutputError(ForgeError):
    code = "model_output_invalid"


def normalise_arguments(raw: Any) -> dict[str, Any]:
    """Ollama returns arguments as an object; some models/servers emit a JSON string. Anything else is invalid."""
    if raw is None or raw == "":
        return {}
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            val = json.loads(raw)
        except ValueError as exc:
            raise ModelOutputError(f"tool arguments are not valid JSON: {exc}") from exc
        if isinstance(val, dict):
            return val
    raise ModelOutputError("tool arguments must be a JSON object")


def parse_tool_calls(message: dict[str, Any]) -> list[dict[str, Any]]:
    """[{name, arguments, error}] from an assistant message; malformed calls keep an ``error`` instead of crashing the loop."""
    out: list[dict[str, Any]] = []
    for tc in message.get("tool_calls") or []:
        fn = (tc or {}).get("function") or {}
        name = fn.get("name")
        try:
            args = normalise_arguments(fn.get("arguments"))
            err = None
        except ModelOutputError as exc:
            args, err = {}, str(exc)
        if not isinstance(name, str) or not name:
            out.append({"name": "", "arguments": {}, "error": "tool call without a name"})
        else:
            out.append({"name": name, "arguments": args, "error": err})
    return out


class OllamaClient:
    def __init__(self, ai: AIConfig, transport: httpx.BaseTransport | None = None):
        self.ai = ai
        self._transport = transport

    def _client(self, timeout: float | None = None) -> httpx.Client:
        return httpx.Client(base_url=self.ai.base_url.rstrip("/"), timeout=timeout or self.ai.timeout,
                            transport=self._transport)

    # ------------------------------------------------------------------ status
    def status(self, model: str | None = None) -> dict[str, Any]:
        wanted = model or self.ai.model
        info: dict[str, Any] = {"base_url": self.ai.base_url, "model": wanted, "reachable": False, "model_installed": False,
                                "models": [], "error": None}
        try:
            with self._client(timeout=5) as c:
                r = c.get("/api/tags")
                r.raise_for_status()
                names = [m.get("name", "") for m in r.json().get("models", [])]
        except Exception as exc:  # noqa: BLE001 - report, never raise, from a status check
            info["error"] = f"{type(exc).__name__}: {exc}"[:300]
            return info
        info.update(reachable=True, models=names, model_installed=wanted in names or f"{wanted}:latest" in names)
        if not info["model_installed"]:
            info["error"] = f"Model {wanted!r} is not installed on the Ollama server"
        return info

    # ------------------------------------------------------------------ chat
    def chat(self, model: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None,
             temperature: float | None = None, timeout: float | None = None, response_format: Any = None) -> dict[str, Any]:
        options: dict[str, Any] = {"temperature": self.ai.temperature if temperature is None else temperature}
        if self.ai.num_ctx:
            options["num_ctx"] = self.ai.num_ctx
        body: dict[str, Any] = {"model": model, "messages": messages, "stream": False, "options": options,
                                "keep_alive": self.ai.keep_alive}
        if tools:
            body["tools"] = tools
        if response_format is not None:
            body["format"] = response_format      # documented: the string "json" or a JSON schema object
        try:
            with self._client(timeout) as c:
                r = c.post("/api/chat", json=body)
        except (httpx.TransportError, httpx.TimeoutException) as exc:
            raise RetryableError(f"Ollama is unreachable at {self.ai.base_url}: {type(exc).__name__}") from exc
        if r.status_code >= 500 or r.status_code == 429:
            raise RetryableError(f"Ollama returned HTTP {r.status_code}: {r.text[:200]}")
        if r.status_code >= 400:
            hint = ""
            if "tool" in r.text.lower():
                hint = " (this model may not support tool calling; pick another model)"
            raise OllamaError(f"Ollama rejected the request (HTTP {r.status_code}): {r.text[:300]}{hint}")
        try:
            data = r.json()
        except ValueError as exc:
            raise RetryableError("Ollama returned a response that was not JSON") from exc
        msg = data.get("message")
        if not isinstance(msg, dict):
            raise RetryableError("Ollama response had no message")
        return data

    # ------------------------------------------------------------------ the tool-calling probe (spec 13.2)
    def probe_tool_calling(self, model: str) -> dict[str, Any]:
        """Ask the model to call a trivial tool and check that it really does, with valid arguments.

        Two checks: it emits a call to the right tool with a correctly typed argument, and then, given the tool result,
        it answers in text using the value. A model that fails either is not trusted to drive Forge.
        """
        token = "probe-" + secrets.token_hex(4)
        tools = [{"type": "function", "function": {
            "name": "lookup_probe_value", "description": "Returns the secret value for a key. Always call this to get it.",
            "parameters": {"type": "object", "properties": {"key": {"type": "string", "description": "the key to look up"}},
                           "required": ["key"]}}}]
        msgs: list[dict[str, Any]] = [
            {"role": "system", "content": "You must use the provided tool whenever you need data. Do not guess."},
            {"role": "user", "content": "Use the tool to look up the key 'alpha' and tell me the value it returns."}]
        result: dict[str, Any] = {"model": model, "passed": False, "stage": "call", "detail": None}
        try:
            first = self.chat(model, msgs, tools, temperature=0, timeout=min(self.ai.timeout, 120))
            calls = parse_tool_calls(first["message"])
            if not calls:
                result["detail"] = "the model answered in text instead of calling the tool"
                return result
            c = calls[0]
            if c["error"] or c["name"] != "lookup_probe_value" or not isinstance(c["arguments"].get("key"), str):
                result["detail"] = f"the model produced an invalid tool call: {c['name']!r} {c['arguments']!r} {c['error'] or ''}".strip()
                return result
            result["stage"] = "follow_up"
            msgs.append(first["message"])
            msgs.append({"role": "tool", "tool_name": "lookup_probe_value", "content": json.dumps({"value": token})})
            second = self.chat(model, msgs, tools, temperature=0, timeout=min(self.ai.timeout, 120))
            if token not in (second["message"].get("content") or ""):
                result["detail"] = "the model did not use the tool result in its answer"
                return result
        except RetryableError as exc:
            result.update(stage="connection", detail=str(exc), retryable=True)
            return result
        except ForgeError as exc:
            result["detail"] = str(exc)
            return result
        result.update(passed=True, stage="done", detail="called the tool correctly and used its result")
        return result
