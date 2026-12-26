"""MCP over HTTP ("streamable HTTP", JSON replies only): POST /mcp. See app/services/agent/mcp.py."""
from __future__ import annotations

import json
from urllib.parse import urlparse

from fastapi import APIRouter, Request, Response

from app.services.agent import mcp

router = APIRouter(tags=["mcp"])
_LOCAL = {"localhost", "127.0.0.1", "::1", "[::1]"}


def _origin_ok(request: Request) -> bool:
    """A web page in the owner's browser must not be able to drive Forge: when the request names an Origin it has to be this machine (MCP spec)."""
    origin = request.headers.get("origin")
    if not origin:
        return True
    host = urlparse(origin).hostname or ""
    return host in _LOCAL or host == (request.url.hostname or "")


def _json(status: int, payload) -> Response:
    return Response(mcp.dumps(payload), status_code=status, media_type="application/json")


@router.post("/mcp")
async def mcp_post(request: Request) -> Response:
    cfg = request.app.state.config
    if not cfg.agent.enabled:
        return _json(403, {"jsonrpc": "2.0", "id": None, "error": {"code": -32000, "message": "the agent is switched off in config.yaml (agent.enabled)"}})
    if not _origin_ok(request):
        return _json(403, {"jsonrpc": "2.0", "id": None, "error": {"code": -32000, "message": "forbidden origin"}})
    try:
        body = json.loads(await request.body())
    except ValueError:
        return _json(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
    cats = {c.strip() for c in request.query_params.get("categories", "").split(",") if c.strip()} or None
    from starlette.concurrency import run_in_threadpool        # tools are synchronous and can take a while (slicing, scanning)
    reply = await run_in_threadpool(mcp.handle_body, request.app.state.agent_runtime, body, cats)
    return Response(status_code=202) if reply is None else _json(200, reply)


@router.get("/mcp")
def mcp_get() -> Response:
    return Response(status_code=405, headers={"Allow": "POST"})
