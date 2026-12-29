"""Show this PC's screen on a Quest, and connect the headset to Forge over USB.

The Quest browser cannot play RTMP, so the screen is sent as JPEG frames that any browser can show. No OBS needed.
"""
from __future__ import annotations

import io
import shutil
import subprocess
import sys

import mss
from PIL import Image, ImageDraw

from app.core.exceptions import InvalidOperationError

MAX_WIDTH = 1920  # sharper than this costs frame rate without being readable in the headset


def screens() -> list[dict[str, int]]:
    """Each monitor's number (from 1) and size."""
    with mss.mss() as grabber:
        return [{"screen": i, "width": m["width"], "height": m["height"]}
                for i, m in enumerate(grabber.monitors) if i]


def _pointer() -> tuple[int, int] | None:
    """Where the mouse is, in screen pixels. Windows only."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes
    point = wintypes.POINT()
    return (point.x, point.y) if ctypes.windll.user32.GetCursorPos(ctypes.byref(point)) else None


def _draw_pointer(picture: Image.Image, x: int, y: int) -> None:
    """An arrow with its tip at (x, y), large enough to follow in a headset."""
    shape = [(0, 0), (0, 28), (7, 22), (12, 33), (18, 30), (13, 20), (22, 19)]
    ImageDraw.Draw(picture).polygon([(x + dx, y + dy) for dx, dy in shape], fill="white", outline="black", width=2)


def frame(screen: int) -> bytes:
    """One JPEG picture of a monitor, with the mouse pointer drawn on."""
    # A new grabber per frame: mss handles belong to one thread, and requests run on many.
    with mss.mss() as grabber:
        if not 1 <= screen < len(grabber.monitors):
            raise InvalidOperationError("there is no screen with that number")
        monitor = grabber.monitors[screen]
        shot = grabber.grab(monitor)
        mouse = _pointer()
    picture = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
    if mouse:
        _draw_pointer(picture, mouse[0] - monitor["left"], mouse[1] - monitor["top"])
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
