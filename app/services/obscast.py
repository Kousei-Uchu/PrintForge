"""Live view of the slicer's monitor on a Quest: OBS captures it and sends it by WebRTC (WHIP) to MediaMTX on this
PC, and the headset's browser plays it (WHEP). Over the USB cable the video travels by TCP.

Forge works only in its own OBS profile and scene collection, both called Forge, so your stream settings are never
touched, and it puts yours back when the cast stops.
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

from app.core.config import AppConfig
from app.core.exceptions import InvalidOperationError
from app.services import cast

RELAY_VERSION = "1.21.2"
RELAY_URL = f"https://github.com/bluenviron/mediamtx/releases/download/v{RELAY_VERSION}/mediamtx_v{RELAY_VERSION}_windows_amd64.zip"
RELAY_SHA256 = "a84224f5a490855684e62ba6fb71e80ea2a5e16aed61883bb58380290e93e467"
HTTP_PORT, MEDIA_PORT = 8889, 8189
NAME = "Forge"
SOURCE = "Slicer screen"
CAPTURE, MONITOR_PROPERTY, SERVICE = "monitor_capture", "monitor_id", "whip_custom"

_lock = threading.Lock()
_relay: subprocess.Popen | None = None
_password = secrets.token_urlsafe(24)               # for the relay; new every time Forge starts
_before: dict[str, str] | None = None               # the profile and collection to put back
_stop = threading.Event()


def relay_exe(cfg: AppConfig) -> Path | None:
    local = cfg.data_dir / "tools" / "mediamtx" / "mediamtx.exe"
    found = str(local) if local.is_file() else shutil.which("mediamtx")
    return Path(found) if found else None


def install_relay(cfg: AppConfig) -> None:
    """Download MediaMTX from its own release page and keep it only if it is exactly the expected file."""
    with urllib.request.urlopen(RELAY_URL, timeout=120) as reply:
        data = reply.read()
    if hashlib.sha256(data).hexdigest() != RELAY_SHA256:
        raise InvalidOperationError("the MediaMTX download did not match its checksum, so it was not installed")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        z.extract("mediamtx.exe", cfg.data_dir / "tools" / "mediamtx")


def obs_exe() -> str | None:
    if sys.platform == "win32":
        path = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "obs-studio" / "bin" / "64bit" / "obs64.exe"
        return str(path) if path.is_file() else None
    return shutil.which("obs")


def relay_config() -> str:
    off = {k: False for k in ("api", "rtsp", "rtmp", "hls", "srt", "moq")}
    return json.dumps(off | {                        # JSON is valid YAML
        "logLevel": "warn", "webrtc": True, "webrtcAddress": f"127.0.0.1:{HTTP_PORT}", "webrtcAllowOrigins": [],
        "webrtcLocalUDPAddress": f":{MEDIA_PORT}", "webrtcLocalTCPAddress": f":{MEDIA_PORT}",
        "webrtcAdditionalHosts": ["127.0.0.1"],
        "authInternalUsers": [{"user": "forge", "pass": _password, "permissions": [{"action": "publish"}, {"action": "read"}]}],
        "paths": {"pc": {}}}, indent=1)


def start_relay(cfg: AppConfig) -> None:
    global _relay
    if _relay is not None and _relay.poll() is None:
        return
    exe = relay_exe(cfg)
    if exe is None:
        raise InvalidOperationError("MediaMTX is not installed; install it from Forge's list of programs")
    folder = cfg.data_dir / "tools" / "mediamtx"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "forge.yml").write_text(relay_config(), encoding="utf-8")
    with open(folder / "relay.log", "wb") as log:
        _relay = subprocess.Popen([str(exe), str(folder / "forge.yml")], cwd=folder, stdout=log, stderr=subprocess.STDOUT,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    time.sleep(0.5)
    if _relay.poll() is not None:
        raise InvalidOperationError(f"MediaMTX stopped at once; see {folder / 'relay.log'}")


def whep(offer: str) -> str:
    """Pass the headset's offer to the relay and return its answer, so the relay's password stays on this PC."""
    token = base64.b64encode(f"forge:{_password}".encode()).decode()
    ask = urllib.request.Request(f"http://127.0.0.1:{HTTP_PORT}/pc/whep", data=offer.encode(),
                                 headers={"Content-Type": "application/sdp", "Authorization": f"Basic {token}"})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(ask, timeout=15) as reply:
            return reply.read().decode()
    except (urllib.error.URLError, OSError) as exc:
        raise InvalidOperationError("the live picture is not ready yet") from exc


def _websocket_settings() -> dict[str, Any]:
    base = Path(os.environ["APPDATA"]) if sys.platform == "win32" else Path.home() / ".config"
    try:
        return json.loads((base / "obs-studio" / "plugin_config" / "obs-websocket" / "config.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}


def _connect(tries: int = 30, launch: bool = True):
    """OBS's own remote control. Starts OBS if it is not running, unless `launch` is off."""
    import obsws_python                               # only needed when casting
    exe, started = obs_exe(), False
    for attempt in range(tries):
        saved = _websocket_settings()
        try:
            client = obsws_python.ReqClient(host="127.0.0.1", port=saved.get("server_port", 4455),
                                          password=saved.get("server_password", ""), timeout=10)
            _ready(client.get_version, tries=60)      # a starting OBS accepts the connection before it is ready
            return client
        except Exception as exc:                      # not listening yet, or the control server is off
            if saved.get("server_enabled") is False:
                raise InvalidOperationError("turn on OBS's remote control first: in OBS, Tools > WebSocket Server "
                                            "Settings > Enable WebSocket server, then OK") from exc
            if launch and not started:
                if exe is None:
                    raise InvalidOperationError("OBS is not installed; install it from Forge's list of programs") from exc
                subprocess.Popen([exe, "--minimize-to-tray", "--disable-shutdown-check"], cwd=str(Path(exe).parent),
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                started = True
            time.sleep(1)
    raise InvalidOperationError("OBS did not answer. Open it and check Tools > WebSocket Server Settings")


def _ready(call, *args, tries: int = 20, **kwargs):
    """OBS refuses requests for a moment while it changes profile or scene collection."""
    for attempt in range(tries):
        try:
            return call(*args, **kwargs)
        except Exception as exc:
            if getattr(exc, "code", None) != 207 or attempt == tries - 1:
                raise
            time.sleep(0.3)


def _monitor(obs, corner: tuple[int, int] | None):
    """OBS's id for the monitor whose top-left corner is `corner`, else its first monitor."""
    items = _ready(obs.get_input_properties_list_property_items, SOURCE, MONITOR_PROPERTY).property_items
    if corner:
        for item in items:
            if f"@ {corner[0]},{corner[1]}" in item["itemName"]:
                return item["itemValue"]
    return items[0]["itemValue"] if items else None


def _show_slicer(obs, last: list) -> None:
    value = _monitor(obs, cast._slicer_corner() or last[0])
    if value is not None and value != last[1]:
        obs.set_input_settings(SOURCE, {MONITOR_PROPERTY: value}, True)
        last[1] = value


def _follow(obs, last: list, stop: threading.Event) -> None:
    while not stop.wait(2):
        try:
            last[0] = cast._slicer_corner() or last[0]
            _show_slicer(obs, last)
        except Exception:                             # OBS was closed
            return


def setup(obs) -> None:
    """Switch to Forge's own profile and scene collection and point them at the relay."""
    global _before
    if obs.get_stream_status().output_active or obs.get_record_status().output_active:
        if obs.get_profile_list().current_profile_name != NAME:
            raise InvalidOperationError("OBS is already streaming or recording; stop that first")
        _ready(obs.stop_stream)
        time.sleep(1)
    profiles = obs.get_profile_list()
    collections = obs.get_scene_collection_list()
    if _before is None:
        _before = {"profile": profiles.current_profile_name, "collection": collections.current_scene_collection_name}
    if NAME not in collections.scene_collections:
        _ready(obs.create_scene_collection, NAME)
    elif collections.current_scene_collection_name != NAME:
        _ready(obs.set_current_scene_collection, NAME)
    if NAME not in profiles.profiles:
        _ready(obs.create_profile, NAME)
    elif profiles.current_profile_name != NAME:
        _ready(obs.set_current_profile, NAME)
    _ready(obs.set_video_settings, 30, 1, 1920, 1080, 1920, 1080)
    scene = _ready(obs.get_current_program_scene).current_program_scene_name
    if SOURCE not in [i["inputName"] for i in obs.get_input_list().inputs]:
        _ready(obs.create_input, scene, SOURCE, CAPTURE, {}, True)
    item = _ready(obs.get_scene_item_id, scene, SOURCE).scene_item_id
    obs.set_scene_item_transform(scene, item, {"boundsType": "OBS_BOUNDS_SCALE_INNER", "boundsWidth": 1920.0,
                                               "boundsHeight": 1080.0, "positionX": 0.0, "positionY": 0.0})
    obs.set_stream_service_settings(SERVICE, {"server": f"http://127.0.0.1:{HTTP_PORT}/pc/whip",
                                              "bearer_token": f"forge:{_password}"})


def start(cfg: AppConfig) -> None:
    global _stop
    with _lock:
        start_relay(cfg)
        obs = _connect()
        try:
            version = obs.get_version().obs_version
            if tuple(int(p) for p in version.split(".")[:2]) < (30, 2):
                raise InvalidOperationError(f"OBS {version} cannot send WebRTC; version 30.2 or newer is needed")
            setup(obs)
            last: list = [cast._slicer_corner(), None]
            _show_slicer(obs, last)
            _ready(obs.start_stream)
        except Exception as exc:
            with contextlib.suppress(Exception):
                _restore(obs)                          # a failed start must not leave OBS on Forge's profile
            if isinstance(exc, InvalidOperationError):
                raise
            raise InvalidOperationError(f"OBS refused: {exc}") from exc
        _stop.set()
        _stop = threading.Event()
        threading.Thread(target=_follow, args=(obs, last, _stop), daemon=True).start()


def _restore(obs) -> None:
    """Stop Forge's stream and switch OBS back to what it had."""
    global _before
    if _before is None:
        return
    if obs.get_stream_status().output_active:
        obs.stop_stream()
        time.sleep(1)
    _ready(obs.set_current_profile, _before["profile"])
    _ready(obs.set_current_scene_collection, _before["collection"])
    _before = None


def stop() -> None:
    """Stop streaming, give OBS back its profile and scene collection, and close the relay."""
    global _before, _relay
    with _lock:
        _stop.set()
        if _before is not None:
            try:
                _restore(_connect(tries=1, launch=False))
            except Exception:                          # OBS is already gone
                pass
            _before = None
        if _relay is not None and _relay.poll() is None:
            _relay.terminate()
        _relay = None


def live() -> bool:
    return _relay is not None and _relay.poll() is None and _before is not None
