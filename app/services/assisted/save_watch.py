"""Has the slicer saved the project Forge opened, and has it finished writing? Checked each time the page asks."""
from __future__ import annotations

import json
import time
import zipfile
from pathlib import Path
from typing import Any

SETTLE_SECONDS = 3.0
_seen: dict[str, tuple[tuple[int, int], float]] = {}


def _signature(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:                       # a slicer may replace the file: it can be missing for a moment
        return None
    return st.st_mtime_ns, st.st_size


def start(path: Path) -> None:
    path.with_suffix(".watch.json").write_text(json.dumps({"baseline": _signature(path)}), encoding="utf-8")
    _seen.pop(str(path), None)


def state(path: Path, now: float | None = None) -> str:
    """'none' (nothing was opened), 'waiting' (not saved yet), 'saving', or 'saved'."""
    try:
        baseline = json.loads(path.with_suffix(".watch.json").read_text(encoding="utf-8"))["baseline"]
    except (OSError, ValueError, KeyError):
        return "none"
    sig = _signature(path)
    if sig is None:
        return "saving"
    if list(sig) == baseline:
        return "waiting"
    now = time.monotonic() if now is None else now
    last = _seen.get(str(path))
    if last is None or last[0] != sig:
        _seen[str(path)] = (sig, now)
        return "saving"
    if now - last[1] < SETTLE_SECONDS:
        return "saving"
    try:
        with zipfile.ZipFile(path) as z:
            z.getinfo("3D/3dmodel.model")
    except (OSError, KeyError, zipfile.BadZipFile):
        return "saving"
    return "saved"
