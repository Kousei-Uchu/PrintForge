"""0.48.0: the agent can read Forge's log and source (read only) and write a fix proposal .md without touching the source."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app.core.config import AppConfig  # noqa: E402
from app.main import create_app  # noqa: E402


def _call(c, name, args):
    r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}).json()["result"]
    return r["isError"], json.loads(r["content"][0]["text"])


def test_log_source_and_proposal(tmp_path):
    share = tmp_path / "share"
    cfg = AppConfig.model_validate({"database": {"path": str(tmp_path / "data" / "f.db")}, "export": {"share_dir": str(share)}})
    cfg.log_dir.mkdir(parents=True, exist_ok=True)
    (cfg.log_dir / "forge.log").write_text("\n".join(json.dumps(x) for x in [
        {"ts": "2099-01-01T00:00:00.000Z", "level": "ERROR", "logger": "forge.tasks", "message": "tool search_assets crashed", "exception": "Traceback...\nAttributeError: 'Query' object has no attribute 'strip'"},
        {"ts": "2099-01-01T00:00:01.000Z", "level": "ERROR", "logger": "forge.tasks", "message": "tool search_assets crashed", "exception": "Traceback...\nAttributeError: 'Query' object has no attribute 'strip'"},
        {"ts": "2099-01-01T00:00:02.000Z", "level": "INFO", "logger": "forge", "message": "fine"}]) + "\n")
    with TestClient(create_app(cfg, start_workers=False)) as c:
        err, d = _call(c, "summarise_forge_errors", {"since_hours": 24 * 14})
        assert not err and d["result"]["distinct_problems"] == 1 and d["result"]["problems"][0]["count"] == 2
        err, d = _call(c, "read_forge_log", {"level": "ERROR", "contains": "search_assets"})
        assert d["result"]["matched"] == 2
        err, d = _call(c, "read_source_file", {"path": "app/__init__.py"})
        assert not err and "__version__" in d["result"]["text"]
        for bad in ("config/config.yaml", ".env", "../etc/passwd", "data/forge.db", "app/../.env"):
            err, d = _call(c, "read_source_file", {"path": bad})
            assert err, bad
        err, d = _call(c, "search_source", {"pattern": "def handle_body"})
        assert not err and d["result"]["hits"][0]["path"].endswith("mcp.py")
        err, d = _call(c, "propose_source_fix", {"title": "Query default leaks into tool", "problem": "search_assets crashes when source_host is omitted",
                                                 "evidence": "AttributeError: 'Query' object has no attribute 'strip'", "root_cause": "call_route passes marker objects (base.py line 120)",
                                                 "proposed_change": "--- a/x\n+++ b/x\n@@\n-a\n+b", "files": ["app/services/agent/tools/base.py"]})
        assert not err
        f = Path(d["result"]["written"])
        assert f.parent == share and "## Root cause" in f.read_text(encoding="utf-8") and "INDEX.md" in d["result"]["index"]
