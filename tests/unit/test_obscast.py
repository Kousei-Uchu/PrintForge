"""The live view's rules that do not need OBS or a display."""
import json
from types import SimpleNamespace

import pytest

from app.core.exceptions import InvalidOperationError
from app.services import obscast


def test_relay_only_answers_this_pc_and_needs_a_password():
    config = json.loads(obscast.relay_config())
    assert config["webrtcAddress"].startswith("127.0.0.1:")
    assert [u["user"] for u in config["authInternalUsers"]] == ["forge"]


def test_someone_elses_stream_is_left_alone(monkeypatch):
    on = SimpleNamespace(output_active=True)
    obs = SimpleNamespace(get_stream_status=lambda: on, get_record_status=lambda: on,
                          get_profile_list=lambda: SimpleNamespace(current_profile_name="Twitch"))
    with pytest.raises(InvalidOperationError):
        obscast.setup(obs)


def test_a_download_that_does_not_match_is_not_installed(tmp_path, monkeypatch):
    import io
    monkeypatch.setattr(obscast.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(b"something else"))
    with pytest.raises(InvalidOperationError):
        obscast.install_relay(SimpleNamespace(data_dir=tmp_path))
    assert not list(tmp_path.iterdir())


def test_picks_obs_monitor_by_position():
    items = [{"itemName": "A: 1920x1080 @ 0,0 (Primary Monitor)", "itemValue": "a"}, {"itemName": "B: 2560x1440 @ 1920,0", "itemValue": "b"}]
    obs = SimpleNamespace(get_input_properties_list_property_items=lambda *a: SimpleNamespace(property_items=items))
    assert obscast._monitor(obs, (1920, 0)) == "b"
    assert obscast._monitor(obs, None) == "a"


def test_stopping_does_not_reopen_a_closed_obs(monkeypatch):
    import sys

    def refuse(**_):
        raise ConnectionRefusedError

    ran = []
    monkeypatch.setitem(sys.modules, "obsws_python", SimpleNamespace(ReqClient=refuse))
    monkeypatch.setattr(obscast, "_websocket_settings", lambda: {"server_port": 4455})
    monkeypatch.setattr(obscast, "obs_exe", lambda: "obs")
    monkeypatch.setattr(obscast.subprocess, "Popen", lambda *a, **k: ran.append(a))
    monkeypatch.setattr(obscast.time, "sleep", lambda _: None)
    monkeypatch.setattr(obscast, "_before", {"profile": "Mine", "collection": "Mine"})
    obscast.stop()
    assert not ran


def test_status_says_not_live_before_a_cast(monkeypatch):
    from app.api.routes import cast as routes

    monkeypatch.setattr(obscast, "_relay", None)
    assert routes.live_status() == {"live": False}
