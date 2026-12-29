from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes import changes


def test_a_window_hears_only_about_other_windows():
    app = FastAPI()

    @app.post("/api/things")
    def write() -> dict:
        return {}

    @app.post("/api/things/slice-plan")
    def read() -> dict:
        return {}

    changes.install(app)
    c = TestClient(app)

    def ask(window, since=0):
        return c.get(f"/api/changes?since={since}&window={window}").json()

    c.post("/api/things/slice-plan", headers={"X-Forge-Window": "a"})
    c.post("/api/missing", headers={"X-Forge-Window": "a"})               # failed requests change nothing
    assert ask("b")["rev"] == 0
    c.post("/api/things", headers={"X-Forge-Window": "a"})
    assert ask("b")["changed"] and not ask("a")["changed"]
    assert not ask("b", since=1)["changed"]
