"""The headset's PC screen page. The screen and adb are faked: no display or headset is needed."""
import pytest

from app.core.exceptions import InvalidOperationError
from app.services import cast


def test_connect_forwards_each_port(monkeypatch):
    ran = []
    monkeypatch.setattr(cast.shutil, "which", lambda _: "adb")
    monkeypatch.setattr(cast.subprocess, "run",
                        lambda cmd, **_: ran.append(cmd) or type("R", (), {"returncode": 0, "stderr": ""})())
    cast.connect([8765, 5000])
    assert ran == [["adb", "reverse", "tcp:8765", "tcp:8765"], ["adb", "reverse", "tcp:5000", "tcp:5000"]]


def test_connect_without_adb_says_so(monkeypatch):
    monkeypatch.setattr(cast.shutil, "which", lambda _: None)
    with pytest.raises(InvalidOperationError):
        cast.connect([8765])


def test_follows_the_slicer_between_screens(monkeypatch):
    monitors = [{}, {"left": 0, "top": 0}, {"left": 1920, "top": 0}]
    for corner, expected in ((None, 1), ((1920, 0), 2), (None, 2), ((0, 0), 1)):      # closed slicer: stay put
        monkeypatch.setattr(cast, "_slicer_corner", lambda: corner)
        monkeypatch.setattr(cast, "_seen", (float("-inf"), cast._seen[1]))
        assert cast.slicer_screen(monitors) == expected
