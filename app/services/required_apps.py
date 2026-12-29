"""The desktop programs Forge needs, whether they are here, and installing one when the person asks."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from app.core.config import AppConfig
from app.core.exceptions import InvalidOperationError
from app.services.environment import detect_blender, detect_slicers

# minimum / maximum are only filled in where Forge has a real reason for them
APPS: dict[str, dict[str, Any]] = {
    "blender": {"name": "Blender", "why": "renders pictures", "minimum": "4.5", "maximum": None, "required": True,
                "winget": "BlenderFoundation.Blender", "brew": "blender", "url": "https://www.blender.org/download/"},
    "orcaslicer": {"name": "OrcaSlicer", "why": "slicing (this or Bambu Studio)", "minimum": None, "maximum": None, "required": True,
                   "winget": "SoftFever.OrcaSlicer", "brew": "orcaslicer", "url": "https://github.com/SoftFever/OrcaSlicer/releases"},
    "bambu_studio": {"name": "Bambu Studio", "why": "slicing (this or OrcaSlicer)", "minimum": None, "maximum": None, "required": True,
                     "winget": "Bambulab.Bambustudio", "brew": "bambu-studio", "url": "https://bambulab.com/en/download/studio"},
    "obs": {"name": "OBS Studio", "why": "casting; no Forge feature uses it yet", "minimum": None, "maximum": None, "required": False,
            "winget": "OBSProject.OBSStudio", "brew": "obs", "url": "https://obsproject.com/download"},
}
_installs: dict[str, subprocess.Popen[bytes]] = {}


def _number(version: str) -> tuple[int, ...]:
    return tuple(int(p) for p in version.split(".")[:3] if p.isdigit())


def _blender(cfg: AppConfig) -> tuple[bool, str | None]:
    found = detect_blender(cfg)
    if not found.get("found"):
        return False, None
    try:
        out = subprocess.run([str(found["path"]), "--version"], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL).stdout
        words = out.split()
        return True, words[1] if len(words) > 1 and words[0] == "Blender" else None
    except (OSError, subprocess.TimeoutExpired):
        return True, None


def _obs() -> bool:
    places = [Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "obs-studio/bin/64bit/obs64.exe", Path("/Applications/OBS.app")]
    return bool(shutil.which("obs")) or any(p.exists() for p in places)


def _command(app: dict[str, Any]) -> list[str] | None:
    if sys.platform == "win32" and shutil.which("winget"):
        return ["winget", "install", "-e", "--id", app["winget"]]
    if sys.platform == "darwin" and shutil.which("brew"):
        return ["brew", "install", "--cask", app["brew"]]
    return None


def status(cfg: AppConfig) -> dict[str, Any]:
    slicers = detect_slicers(cfg)
    have = {key: (bool(slicers.get(key, {}).get("found")), None) for key in ("orcaslicer", "bambu_studio")}
    have["blender"] = _blender(cfg)
    have["obs"] = (_obs(), None)
    rows = []
    for key, app in APPS.items():
        found, version = have[key]
        too_old = bool(version and app["minimum"] and _number(version) < _number(app["minimum"]))
        running = _installs.get(key)
        rows.append({"key": key, "name": app["name"], "why": app["why"], "minimum": app["minimum"], "maximum": app["maximum"],
                     "required": app["required"], "found": found, "version": version, "too_old": too_old, "url": app["url"],
                     "can_install": _command(app) is not None, "installing": running is not None and running.poll() is None})
    ok = {r["key"]: r["found"] and not r["too_old"] for r in rows}
    missing = ([] if ok["blender"] else ["blender"]) + ([] if ok["orcaslicer"] or ok["bambu_studio"] else ["orcaslicer", "bambu_studio"])
    return {"apps": rows, "missing": missing}


def install(key: str) -> None:
    """Run the system's own package manager for one listed program, in a window where the person sees and accepts its prompts."""
    app = APPS.get(key)
    command = _command(app) if app else None
    if command is None:
        raise InvalidOperationError("Forge cannot install this here; use the download link")
    running = _installs.get(key)
    if running is not None and running.poll() is None:
        return
    flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    try:
        _installs[key] = subprocess.Popen(command, creationflags=flags)
    except OSError as exc:
        raise InvalidOperationError(f"could not start the installer: {exc}") from exc
