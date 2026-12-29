"""Background work reaching open windows."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes import changes
from app.core import notify


def test_finished_background_work_is_heard_even_when_it_fails():
    app = FastAPI()
    changes.install(app)
    client = TestClient(app)
    before = client.get("/api/changes?window=a").json()["rev"]

    @notify.announces
    def work():
        raise ValueError

    with pytest.raises(ValueError):
        work()
    assert client.get(f"/api/changes?since={before}&window=a").json()["changed"]
