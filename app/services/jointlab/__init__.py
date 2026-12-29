"""JointLab, the posing package Forge depends on. Forge starts it, owns it and stops it; nobody launches it by hand."""
from __future__ import annotations

import atexit
import importlib.util
import socket
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

from app.core.config import AppConfig

_lock = threading.Lock()
_proc: subprocess.Popen[bytes] | None = None
_port = 0
PROJECT = Path(__file__).resolve().parents[3]


def home(cfg: AppConfig) -> Path:
    return cfg.data_dir / "jointlab"


def installed() -> bool:
    return importlib.util.find_spec("jointlab") is not None


def _listening(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.2)
        return s.connect_ex(("127.0.0.1", port)) == 0


def ensure(cfg: AppConfig) -> dict[str, Any]:
    """Start JointLab if it is not running, and say where it is. Does not wait for it to come up."""
    global _proc, _port
    if not installed():
        return {"installed": False, "ready": False, "url": None, "error": "JointLab is not installed. Run: pip install -r requirements.txt"}
    with _lock:
        if _proc is None or _proc.poll() is not None:
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                _port = s.getsockname()[1]
            home(cfg).mkdir(parents=True, exist_ok=True)
            with open(home(cfg) / "server.log", "ab") as log:
                _proc = subprocess.Popen([sys.executable, "-m", "app.services.jointlab.child", str(_port), str(home(cfg))],
                                         cwd=PROJECT, stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT)
        return {"installed": True, "ready": _listening(_port), "url": f"http://127.0.0.1:{_port}/", "error": None}


def stop() -> None:
    global _proc
    with _lock:
        if _proc is not None and _proc.poll() is None:
            _proc.terminate()
            try:
                _proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                _proc.kill()
        _proc = None


atexit.register(stop)
