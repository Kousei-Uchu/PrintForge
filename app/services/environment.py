"""Phase 0 environment detection: Ollama reachability and slicer installations.

Slicer detection only locates the executable. Version detection and CLI flag verification belong to
Phase 4 and must be done against the installed binary, so nothing is run here.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx

from app.core.config import AIConfig, AppConfig

IS_WINDOWS = os.name == "nt"
IS_MAC = sys.platform == "darwin"

_WINDOWS_CANDIDATES = {
    "orcaslicer": [
        r"C:\Program Files\OrcaSlicer\orca-slicer.exe",
        r"C:\Program Files\OrcaSlicer\OrcaSlicer.exe",
        r"%LOCALAPPDATA%\Programs\OrcaSlicer\orca-slicer.exe",
    ],
    "bambu_studio": [
        r"C:\Program Files\Bambu Studio\bambu-studio.exe",
        r"%LOCALAPPDATA%\Programs\Bambu Studio\bambu-studio.exe",
    ],
}
_MAC_CANDIDATES = {
    "orcaslicer": [
        "/Applications/OrcaSlicer.app/Contents/MacOS/OrcaSlicer",
        "~/Applications/OrcaSlicer.app/Contents/MacOS/OrcaSlicer",
        "/opt/homebrew/bin/orca-slicer",
        "/usr/local/bin/orca-slicer",
    ],
    "bambu_studio": [
        "/Applications/BambuStudio.app/Contents/MacOS/BambuStudio",
        "~/Applications/BambuStudio.app/Contents/MacOS/BambuStudio",
        "/opt/homebrew/bin/bambu-studio",
        "/usr/local/bin/bambu-studio",
    ],
}
_PATH_NAMES = {
    "orcaslicer": ["orca-slicer", "OrcaSlicer"],
    "bambu_studio": ["bambu-studio", "BambuStudio"],
}


def detect_slicers(config: AppConfig) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for key in ("orcaslicer", "bambu_studio"):
        sc = getattr(config.slicers, key)
        found: str | None = None
        source: str | None = None
        if sc.executable:
            exe = os.path.expanduser(os.path.expandvars(sc.executable))
            if Path(exe).is_file():
                found, source = exe, "config"
        else:
            for name in _PATH_NAMES[key]:
                hit = shutil.which(name)
                if hit:
                    found, source = hit, "PATH"
                    break
            if not found and IS_WINDOWS:
                for cand in _WINDOWS_CANDIDATES[key]:
                    p = os.path.expandvars(cand)
                    if Path(p).is_file():
                        found, source = p, "default install location"
                        break
            if not found and IS_MAC:
                for cand in _MAC_CANDIDATES[key]:
                    p = os.path.expanduser(cand)
                    if Path(p).is_file():
                        found, source = p, "default macOS location"
                        break
        out[key] = {"enabled": sc.enabled, "found": found is not None, "path": found, "detected_via": source}
    return out


async def check_ollama(ai: AIConfig, timeout: float = 2.0) -> dict[str, Any]:
    result: dict[str, Any] = {
        "base_url": ai.base_url, "configured_model": ai.model, "reachable": False,
        "model_installed": False, "models": [], "error": None,
    }
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.get(f"{ai.base_url.rstrip('/')}/api/tags")
            resp.raise_for_status()
            models = [m.get("name", "") for m in resp.json().get("models", [])]
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"[:300]
        return result
    result["reachable"] = True
    result["models"] = models
    result["model_installed"] = ai.model in models or f"{ai.model}:latest" in models
    if not result["model_installed"]:
        result["error"] = f"Model {ai.model!r} is not installed on the Ollama server"
    return result


# Blender (milestone 4 groundwork). The first candidate is the location the owner believed it to be at; the usual installer locations follow.
# Nothing here has been checked on the owner's machine (DECISIONS D40).
_BLENDER_WINDOWS = [
    r"%APPDATA%\Blender Foundation\5.3\blender.exe",
    r"%USERPROFILE%\AppData\Roaming\Blender Foundation\5.3\blender.exe",
    r"%LOCALAPPDATA%\Programs\Blender Foundation\Blender 5.3\blender.exe",
    r"C:\Program Files\Blender Foundation\Blender 5.3\blender.exe",
    r"C:\Program Files (x86)\Steam\steamapps\common\Blender\blender.exe",
]
_BLENDER_MAC = [
    "/Applications/Blender.app/Contents/MacOS/Blender",
    "~/Applications/Blender.app/Contents/MacOS/Blender",
    "/Applications/Blender 5.3.app/Contents/MacOS/Blender",
    "/opt/homebrew/bin/blender",
    "/usr/local/bin/blender",
]


_BLENDER_FOLDERS = [
    r"%APPDATA%\Blender Foundation",
    r"%USERPROFILE%\AppData\Roaming\Blender Foundation",
    r"%LOCALAPPDATA%\Programs\Blender Foundation",
    r"C:\Program Files\Blender Foundation",
]


def scan_blender_folder(folder: Path) -> list[Path]:
    """Every blender executable up to two levels below `folder` (Windows .exe or macOS bundle binary).
    5.3 first, then the rest in name order. Only looks, never runs anything."""
    if not folder.is_dir():
        return []
    patterns = ("*/blender.exe", "*/*/blender.exe") if IS_WINDOWS else ("*/Blender.app/Contents/MacOS/Blender", "*/Contents/MacOS/Blender", "*/blender")
    found: list[Path] = []
    for pat in patterns:
        found.extend(folder.glob(pat))
    hits = sorted({p for p in found if p.is_file()}, key=lambda p: (("5.3" not in str(p)), str(p)))
    return hits


_REG_KEYS = [r"HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\blender.exe", r"HKCU\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\blender.exe"]
_DEEP_SEARCH = ["powershell", "-NoProfile", "-Command",
                r"Get-ChildItem -Path C:\ -Filter blender.exe -Recurse -ErrorAction SilentlyContinue | Select-Object -ExpandProperty FullName"]


def registry_blender(run: Any = subprocess.run) -> list[str]:
    """Ask Windows where blender.exe is registered (`reg query ... /ve` on the App Paths key, machine-wide first, then this user). Windows only;
    returns the paths that exist. Not tested against a real Windows registry (D53.1)."""
    if not IS_WINDOWS:
        return []
    out: list[str] = []
    for key in _REG_KEYS:
        try:
            r = run(["reg", "query", key, "/ve"], capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            continue
        for m in re.finditer(r"REG_SZ\s+(.+?)\s*$", r.stdout or "", re.M):
            p = m.group(1).strip().strip('"')
            if p.lower().endswith("blender.exe") and Path(p).is_file() and p not in out:
                out.append(p)
    return out


def deep_find_blender(run: Any = subprocess.run, timeout: int = 240) -> dict[str, Any]:
    """The slow last resort: search for Blender on disk. Only ever started by a button press, never at startup.
    Windows: scans C:\\ with PowerShell. macOS: uses Spotlight (mdfind) for Blender.app bundles and common binaries."""
    if IS_WINDOWS:
        try:
            r = run(_DEEP_SEARCH, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return {"ran": True, "paths": [], "error": f"the search took longer than {timeout} seconds and was stopped"}
        except (OSError, subprocess.SubprocessError) as exc:
            return {"ran": False, "paths": [], "error": f"could not start PowerShell: {exc}"}
        paths = sorted({ln.strip() for ln in (r.stdout or "").splitlines() if ln.strip().lower().endswith("blender.exe") and Path(ln.strip()).is_file()},
                       key=lambda p: (("5.3" not in p), p))
        return {"ran": True, "paths": paths, "error": None}
    if IS_MAC:
        try:
            r = run(["mdfind", "kMDItemCFBundleIdentifier == 'org.blenderfoundation.blender'"], capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return {"ran": True, "paths": [], "error": f"the search took longer than {timeout} seconds and was stopped"}
        except (OSError, subprocess.SubprocessError) as exc:
            return {"ran": False, "paths": [], "error": f"could not start Spotlight search (mdfind): {exc}"}
        paths: list[str] = []
        for ln in (r.stdout or "").splitlines():
            ln = ln.strip()
            if not ln:
                continue
            p = Path(ln)
            # mdfind may return the .app bundle or the binary; accept both.
            cand = p / "Contents/MacOS/Blender" if p.suffix == ".app" else p
            if cand.is_file() and str(cand) not in paths:
                paths.append(str(cand))
        # Also pick up Homebrew / PATH installs.
        for name in ("blender",):
            hit = shutil.which(name)
            if hit and hit not in paths:
                paths.append(hit)
        paths.sort(key=lambda p: (("5.3" not in p), p))
        return {"ran": True, "paths": paths, "error": None}
    return {"ran": False, "paths": [], "error": "deep search is only available on Windows and macOS"}


def _confirmed_file(config: AppConfig) -> Path:
    return Path(config.database.path).parent / "confirmed_paths.json"


def load_confirmed(config: AppConfig) -> dict[str, str]:
    """Paths the owner confirmed from a suggestion (kept beside the database; config.yaml still wins)."""
    import json
    try:
        data = json.loads(_confirmed_file(config).read_text(encoding="utf-8"))
        return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)}
    except (OSError, ValueError):
        return {}


def save_confirmed(config: AppConfig, key: str, path: str) -> None:
    import json
    data = load_confirmed(config)
    data[key] = path
    f = _confirmed_file(config)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(data, indent=2), encoding="utf-8")


def detect_blender(config: AppConfig, run: Any = subprocess.run) -> dict[str, Any]:
    bc = config.blender
    found: str | None = None
    source: str | None = None
    tried: list[str] = []
    if bc.executable:
        exe = os.path.expanduser(os.path.expandvars(bc.executable))
        tried.append(bc.executable)
        if Path(exe).is_file():
            found, source = exe, "config"
    else:
        conf = load_confirmed(config).get("blender")
        if conf:
            tried.append(conf + " (confirmed earlier)")
            if Path(conf).is_file():
                found, source = conf, "confirmed by you"
        hit = None if found else shutil.which("blender")
        if not found:
            tried.append("blender (on PATH)")
        if hit:
            found, source = hit, "PATH"
        if not found and IS_WINDOWS:
            tried.append("Windows registry (App Paths)")
            reg = registry_blender(run)
            if reg:
                found, source = reg[0], "Windows registry"
        if not found and IS_WINDOWS:
            for cand in _BLENDER_WINDOWS:
                p = os.path.expandvars(cand)
                tried.append(p)
                if "%" not in p and Path(p).is_file():
                    found, source = p, "default location"
                    break
        if not found and IS_MAC:
            for cand in _BLENDER_MAC:
                p = os.path.expanduser(cand)
                tried.append(p)
                if Path(p).is_file():
                    found, source = p, "default macOS location"
                    break
        if not found and IS_WINDOWS:
            for folder in _BLENDER_FOLDERS:
                f = os.path.expandvars(folder)
                tried.append(f + r"\**\blender.exe")
                if "%" in f:
                    continue
                hits = scan_blender_folder(Path(f))
                if hits:
                    found, source = str(hits[0]), "folder scan"
                    break
    return {"enabled": bc.enabled, "found": found is not None, "path": found, "detected_via": source, "tried": tried}


def probe_blender(executable: str, timeout: int = 20) -> dict[str, Any]:
    """Run `<exe> --version` (a documented, side-effect-free Blender flag) and read the version from its first line.

    Only the executable and its version are checked. That a Forge script runs under it, and that the material input names match 5.3, is NOT checked.
    """
    out: dict[str, Any] = {"executable": executable, "ok": False, "version": None, "major_minor": None, "banner": [], "error": None,
                           "scripts_verified": False}
    try:
        proc = subprocess.run([executable, "--version"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, timeout=timeout)
    except subprocess.TimeoutExpired:
        out["error"] = f"--version did not finish within {timeout}s"
        return out
    except OSError as exc:
        out["error"] = f"could not start: {exc}"
        return out
    text = proc.stdout.decode("utf-8", errors="replace")
    out["banner"] = [ln.strip() for ln in text.splitlines() if ln.strip()][:3]
    m = re.search(r"Blender\s+(\d+)\.(\d+)(?:\.(\d+))?", text)
    if not m:
        out["error"] = "the program ran but did not report a Blender version"
        return out
    out["version"] = ".".join(g for g in m.groups() if g is not None)
    out["major_minor"] = f"{m.group(1)}.{m.group(2)}"
    out["ok"] = True
    if out["major_minor"] != "5.3":
        out["error"] = f"found Blender {out['version']}; Forge's render notes assume 5.3"
    return out


def check_orca_master_preset(config: AppConfig) -> dict:
    """Look at the configured Orca Master Filament Preset without changing anything (DECISIONS D47).

    Reports whether the path is set, the file exists and parses as a JSON object, and the `name`/`type`/`inherits` keys if it has them.
    It does not say the preset is right for any printer; Orca's preset schema beyond those keys is not confirmed.
    """
    import json
    from pathlib import Path

    raw = orca_master_path(config)
    if not raw:
        return {"configured": False, "path": None, "exists": False, "valid": False,
                "error": "not set (find it from the Assisted page, or slicers.orca_master_filament_preset in config.yaml)"}
    p = Path(raw).expanduser()
    out: dict = {"configured": True, "path": str(p), "exists": p.is_file(), "valid": False,
                 "source": "config.yaml" if config.slicers.orca_master_filament_preset else "confirmed by you"}
    if not out["exists"]:
        out["error"] = "file not found"
        return out
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        out["error"] = f"could not read as JSON: {exc}"
        return out
    if not isinstance(data, dict):
        out["error"] = "JSON is not an object"
        return out
    out.update(valid=True, name=data.get("name"), type=data.get("type"), inherits=data.get("inherits"))
    if data.get("type") not in (None, "filament"):
        out["warning"] = f"type is {data.get('type')!r}, not 'filament'"
    return out


def orca_master_path(config: AppConfig) -> str | None:
    """The Orca Master Filament Preset: config.yaml wins, else the path the owner confirmed from a suggestion (D57)."""
    return config.slicers.orca_master_filament_preset or load_confirmed(config).get("orca_master_filament_preset")


def orca_preset_roots() -> list[Path]:
    """Where Orca keeps the user's own presets (`<root>/user/<account>/filament/*.json`), by operating system. From knowledge of Orca's layout, not
    checked against the owner's machine (D57)."""
    import platform
    home = Path.home()
    if IS_WINDOWS or os.name == "nt":
        base = os.environ.get("APPDATA")
        return [Path(base) / "OrcaSlicer" if base else home / "AppData" / "Roaming" / "OrcaSlicer"]
    if platform.system() == "Darwin":
        return [home / "Library" / "Application Support" / "OrcaSlicer"]
    return [home / ".config" / "OrcaSlicer"]


def find_orca_presets(roots: list[Path] | None = None) -> list[dict[str, Any]]:
    """The user's Orca filament presets found on disk, the ones with 'master' in their name first, then newest first. Read only."""
    import json
    found: list[dict[str, Any]] = []
    for root in (roots if roots is not None else orca_preset_roots()):
        for f in sorted((root / "user").glob("*/filament/*.json"))[:500]:
            try:
                data = json.loads(f.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            name = str(data.get("name") or f.stem)
            found.append({"path": str(f), "name": name, "type": data.get("type"), "inherits": data.get("inherits"),
                          "master_like": "master" in name.lower() or "master" in f.stem.lower(), "mtime": f.stat().st_mtime})
    found.sort(key=lambda x: (not x["master_like"], -x["mtime"]))
    return found
