"""Show this PC's screen on a Quest, and connect the headset to Forge over USB.

The Quest browser cannot play RTMP, so the screen is sent as JPEG frames that any browser can show. No OBS needed.
"""
from __future__ import annotations

import io
import shutil
import subprocess

import mss
from PIL import Image

from app.core.exceptions import InvalidOperationError

MAX_WIDTH = 1920  # sharper than this costs frame rate without being readable in the headset


def screens() -> list[dict[str, int]]:
    """Each monitor's number (from 1) and size."""
    with mss.mss() as grabber:
        return [{"screen": i, "width": m["width"], "height": m["height"]}
                for i, m in enumerate(grabber.monitors) if i]


def frame(screen: int) -> bytes:
    """One JPEG picture of a monitor. The mouse pointer is not part of a screen grab."""
    # A new grabber per frame: mss handles belong to one thread, and requests run on many.
    with mss.mss() as grabber:
        if not 1 <= screen < len(grabber.monitors):
            raise InvalidOperationError("there is no screen with that number")
        shot = grabber.grab(grabber.monitors[screen])
    picture = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
    picture.thumbnail((MAX_WIDTH, MAX_WIDTH))
    out = io.BytesIO()
    picture.save(out, "JPEG", quality=70)
    return out.getvalue()


def connect(ports: list[int]) -> None:
    """Make the headset's localhost ports reach this PC, over the USB cable."""
    adb = shutil.which("adb")
    if not adb:
        raise InvalidOperationError("adb was not found. Install Android Platform Tools, then restart Forge")
    for port in ports:
        try:
            done = subprocess.run([adb, "reverse", f"tcp:{port}", f"tcp:{port}"],
                                  capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise InvalidOperationError(f"could not run adb: {exc}") from exc
        if done.returncode:
            raise InvalidOperationError(f"adb: {done.stderr.strip() or 'failed'}. Is the Quest plugged in, "
                                        "in developer mode, with USB debugging allowed?")
