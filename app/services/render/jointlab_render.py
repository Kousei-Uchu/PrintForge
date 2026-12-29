"""Render uploaded JointLab scenes (scene.json + model.glb) in the background, one at a time, in the order asked."""
from __future__ import annotations

import base64
import binascii
import hashlib
import itertools
import json
import queue
import re
import threading
import uuid
from pathlib import Path
from typing import Any

from app.core import notify
from app.core.config import AppConfig
from app.core.exceptions import InvalidOperationError, NotFoundError
from app.services.render import builder

SCRIPT = Path(__file__).parent / "blender_scripts" / "jointlab_scene.py"
MAX_MODEL = 200 * 1024 * 1024
_queue: queue.PriorityQueue = queue.PriorityQueue()      # previews first, then in the order asked
_order = itertools.count()
_pending: dict[str, tuple] = {}          # render id -> what was asked, for everything queued or rendering
_lock = threading.Lock()
_worker: threading.Thread | None = None


def _root(cfg: AppConfig) -> Path:
    return cfg.data_dir / "render" / "jointlab"


def _write(folder: Path, **status: Any) -> None:
    (folder / "status.json").write_text(json.dumps(status), encoding="utf-8")


def save(cfg: AppConfig, scene_text: str, glb_base64: str) -> Path:
    """Check the two files belong together and store them in a new folder."""
    try:
        scene = json.loads(scene_text)
        glb = base64.b64decode(glb_base64, validate=True)
        kind, version, model = scene["format"], scene["version"], scene["model"]
        wanted = model["sha256"]
    except (ValueError, KeyError, TypeError, binascii.Error) as exc:
        raise InvalidOperationError("these are not a JointLab scene.json and model.glb") from exc
    if (kind, version) != ("jointlab-scene", 1):
        raise InvalidOperationError("only jointlab-scene version 1 can be rendered")
    if len(glb) > MAX_MODEL:
        raise InvalidOperationError("model.glb is over 200 MB")
    if hashlib.sha256(glb).hexdigest() != wanted:
        raise InvalidOperationError("this model.glb does not belong to this scene.json")
    model["file"] = "model.glb"                      # never follow a path from the upload
    folder = _root(cfg) / uuid.uuid4().hex
    folder.mkdir(parents=True)
    (folder / "model.glb").write_bytes(glb)
    (folder / "scene.json").write_text(json.dumps(scene), encoding="utf-8")
    return folder


@notify.announces
def _run(exe: str, folder: Path, samples: int, name: str) -> None:
    try:
        _write(folder, state="rendering", name=name)
        spec = folder / "render.spec.json"
        spec.write_text(json.dumps({"folder": str(folder), "out": str(folder / "render.png"), "samples": samples}), encoding="utf-8")
        builder.run_blender(exe, spec, folder / "blender.log", timeout=1800, script=SCRIPT)
        if not (folder / "render.png").is_file():
            raise InvalidOperationError("Blender finished without writing a picture")
        _write(folder, state="done", name=name)
    except Exception as exc:                          # the page shows the reason
        _write(folder, state="failed", name=name, error=str(exc))


def _work() -> None:
    while True:
        _, _, exe, folder, samples, name = _queue.get()
        try:
            _run(exe, folder, samples, name)
        finally:
            with _lock:
                _pending.pop(folder.name, None)
            _queue.task_done()


def start(cfg: AppConfig, scene_text: str, glb_base64: str, samples: int, name: str, first: bool = False) -> str:
    """Queue a render and return its id. Asking again for a picture that is still waiting does not add a second one."""
    global _worker
    exe = builder.blender_exe(cfg)
    asked = (name, samples, hashlib.sha256(scene_text.encode()).hexdigest())
    with _lock:
        waiting = next((i for i, a in _pending.items() if a == asked), None)
        if waiting:
            return waiting
        folder = save(cfg, scene_text, glb_base64)
        _write(folder, state="queued", name=name)
        _pending[folder.name] = asked
        _queue.put((0 if first else 1, next(_order), exe, folder, samples, name))
        if _worker is None:
            _worker = threading.Thread(target=_work, daemon=True)
            _worker.start()
    return folder.name


def listing(cfg: AppConfig) -> list[dict[str, Any]]:
    """Newest first. A render cut off by a restart shows as failed."""
    found = sorted(_root(cfg).glob("*/status.json"), key=lambda f: (f.parent / "scene.json").stat().st_mtime, reverse=True)
    out = []
    for f in found[:200]:
        status = json.loads(f.read_text(encoding="utf-8") or "{}")
        if status.get("state") in ("queued", "rendering") and f.parent.name not in _pending:
            status.update(state="failed", error="Forge stopped during this render")
        out.append({"id": f.parent.name, **status})
    return out


def image(cfg: AppConfig, render_id: str) -> Path:
    path = _root(cfg) / render_id / "render.png"
    if not re.fullmatch(r"[0-9a-f]{32}", render_id) or not path.is_file():
        raise NotFoundError("that render does not exist")
    return path
