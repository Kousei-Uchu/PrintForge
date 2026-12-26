"""0.47.0: the autopilot job runs end to end on an empty install (every step skips or finishes cleanly), writes its report and is visible over HTTP/MCP."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app.core.config import AppConfig  # noqa: E402
from app.main import create_app  # noqa: E402


def _wait(c, timeout=90):
    end = time.time() + timeout
    while time.time() < end:
        j = c.get("/api/autopilot/latest").json()["job"]
        if j and not j["active"]:
            return j
        time.sleep(0.5)
    raise AssertionError(f"autopilot did not finish: {j}")


def test_empty_install_runs_to_a_report(tmp_path):
    cfg = AppConfig.model_validate({"database": {"path": str(tmp_path / "f.db")}, "autopilot": {"toast": False}})
    with TestClient(create_app(cfg, start_workers=True)) as c:
        assert c.get("/api/autopilot/latest").json() == {"job": None}
        r = c.post("/api/autopilot/run", json={})
        assert r.status_code == 202
        assert c.post("/api/autopilot/run", json={}).status_code in (400, 409, 422)        # one run at a time
        j = _wait(c)
        assert j["status"] == "completed", j
        assert "Forge autopilot finished" in j["summary"] and j["has_report"]
        assert any("scan folders" in x for x in j["needs_you"])                              # no scan_roots set: told, not failed
        rep = c.get(f"/api/autopilot/report/{j['id']}")
        assert rep.status_code == 200 and "Needs you" in rep.text
        names = {t["name"] for t in c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).json()["result"]["tools"]}
        assert {"run_autopilot", "get_autopilot_status"} <= names
        st = c.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "get_autopilot_status", "arguments": {}}}).json()["result"]
        assert json.loads(st["content"][0]["text"])["result"]["status"] == "completed"


def _stl(path: Path, x0: float) -> None:
    """A 10 mm cube at x0 as ASCII STL."""
    import itertools
    v = [(x0 + a * 10, b * 10, c * 10) for a, b, c in itertools.product((0, 1), repeat=3)]
    quads = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    out = ["solid c"]
    for a, b, c, d in quads:
        for t in ((a, b, c), (a, c, d)):
            out.append("facet normal 0 0 0\nouter loop\n" + "\n".join("vertex %g %g %g" % v[i] for i in t) + "\nendloop\nendfacet")
    out.append("endsolid c")
    path.write_text("\n".join(out))


def test_real_file_goes_scan_match_model(tmp_path):
    from app.models.product import Product
    lib = tmp_path / "lib"
    lib.mkdir()
    _stl(lib / "Dog.stl", 0)
    cfg = AppConfig.model_validate({"database": {"path": str(tmp_path / "f.db")}, "filesystem": {"scan_roots": [str(lib)]}, "autopilot": {"toast": False, "auto_confirm_score": 40}})
    with TestClient(create_app(cfg, start_workers=True)) as c:
        with c.app.state.session_factory() as s:
            s.add(Product(shopify_gid="gid://x/1", title="Dog", handle="dog", remote_state="present"))
            s.commit()
        assert c.post("/api/autopilot/run", json={"steps": ["scan", "analyse", "match", "models", "joints"]}).status_code == 202
        j = _wait(c)
        assert j["status"] == "completed", j
        rep = c.app.state.session_factory
        from app.models.product_model import ProductModel
        with rep() as s:
            m = s.query(ProductModel).all()
        assert len(m) == 1 and m[0].objects_json[0]["quantity"] == 1, (j["summary"], j["needs_you"], j["problems"])
