"""0.46.0: Forge as an MCP server (POST /mcp and the stdio relay). Run: python -m pytest tests/unit/test_mcp.py -q"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app.core.config import AppConfig  # noqa: E402
from app.main import create_app  # noqa: E402


def _cfg(tmp_path, **agent):
    return AppConfig.model_validate({"database": {"path": str(tmp_path / "f.db")}, "agent": agent})


def _rpc(c, method, params=None, rid=1, url="/mcp"):
    return c.post(url, json={"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}})


def test_initialize_list_and_call(tmp_path):
    with TestClient(create_app(_cfg(tmp_path), start_workers=False)) as c:
        r = _rpc(c, "initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}).json()["result"]
        assert r["protocolVersion"] == "2025-03-26" and r["serverInfo"]["name"] == "forge" and "tools" in r["capabilities"]
        assert c.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}).status_code == 202
        tools = _rpc(c, "tools/list").json()["result"]["tools"]
        names = {t["name"] for t in tools}
        assert "search_assets" in names and "list_printers" in names
        assert not names & {"apply_shopify_writeback", "request_user_approval", "organise_project"}     # approval-level: hidden by default
        assert all(t["inputSchema"]["type"] == "object" for t in tools)
        res = _rpc(c, "tools/call", {"name": "search_assets", "arguments": {"q": "nothing"}}).json()["result"]     # the call that crashed before 0.45.1
        assert res["isError"] is False and json.loads(res["content"][0]["text"])["ok"] is True
        bad = _rpc(c, "tools/call", {"name": "search_assets", "arguments": {"nope": 1}}).json()["result"]
        assert bad["isError"] is True and "unknown argument" in bad["content"][0]["text"]
        hidden = _rpc(c, "tools/call", {"name": "organise_project", "arguments": {}}).json()["result"]
        assert hidden["isError"] is True and "not available over MCP" in hidden["content"][0]["text"]
        assert "error" in _rpc(c, "nope").json()
        assert _rpc(c, "ping").json()["result"] == {}


def test_categories_and_writes_flag(tmp_path):
    with TestClient(create_app(_cfg(tmp_path, mcp_allow_writes=True), start_workers=False)) as c:
        names = {t["name"] for t in _rpc(c, "tools/list").json()["result"]["tools"]}
        assert "organise_project" in names and "apply_shopify_writeback" not in names
        eq = {t["name"] for t in _rpc(c, "tools/list", url="/mcp?categories=equipment").json()["result"]["tools"]}
        assert eq and "search_assets" not in eq and "list_printers" in eq


def test_foreign_origin_refused_and_disabled_agent(tmp_path):
    with TestClient(create_app(_cfg(tmp_path), start_workers=False)) as c:
        body = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
        assert c.post("/mcp", json=body, headers={"Origin": "https://evil.example"}).status_code == 403
        assert c.post("/mcp", json=body, headers={"Origin": "http://localhost:3000"}).status_code == 200
        assert c.get("/mcp").status_code == 405
        assert c.post("/mcp", content=b"{nope").status_code == 400
    with TestClient(create_app(_cfg(tmp_path, enabled=False), start_workers=False)) as c:
        assert c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 403


def test_stdio_relay_reports_forge_down():
    script = Path(__file__).resolve().parents[2] / "scripts" / "forge_mcp.py"
    msg = json.dumps({"jsonrpc": "2.0", "id": 7, "method": "ping"}) + "\n" + json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n"
    out = subprocess.run([sys.executable, "-I", str(script), "--url", "http://127.0.0.1:9"], input=msg, capture_output=True, text=True, timeout=30)
    lines = [json.loads(x) for x in out.stdout.splitlines()]
    assert len(lines) == 1 and lines[0]["id"] == 7 and "cannot reach Forge" in lines[0]["error"]["message"]
