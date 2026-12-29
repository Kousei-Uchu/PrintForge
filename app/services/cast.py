"""Show this PC's screen on a Quest, and connect the headset to Forge over USB.

The Quest browser cannot play RTMP, so the screen is sent as JPEG frames that any browser can show. No OBS needed.
"""
from __future__ import annotations

import io
import shutil
import subprocess
import sys
import time

import mss
from PIL import Image, ImageDraw

from app.core.exceptions import InvalidOperationError

MAX_WIDTH = 1920  # sharper than this costs frame rate without being readable in the headset
SLICERS = ("orca-slicer.exe", "orcaslicer.exe", "bambu-studio.exe", "bambustudio.exe")
_seen: tuple[float, tuple[int, int] | None] = (0.0, None)


def _slicer_corner() -> tuple[int, int] | None:
    """Top-left corner of the monitor holding the largest open slicer window. Windows only."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes as w
    user, kernel = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")
    each = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)

    class Info(ctypes.Structure):
        _fields_ = [("size", w.DWORD), ("monitor", w.RECT), ("work", w.RECT), ("flags", w.DWORD)]

    user.EnumWindows.argtypes = [each, w.LPARAM]
    user.IsWindowVisible.argtypes = user.IsIconic.argtypes = [w.HWND]
    user.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]
    user.GetWindowRect.argtypes = [w.HWND, ctypes.POINTER(w.RECT)]
    user.MonitorFromWindow.argtypes, user.MonitorFromWindow.restype = [w.HWND, w.DWORD], w.HMONITOR
    user.GetMonitorInfoW.argtypes = [w.HMONITOR, ctypes.POINTER(Info)]
    kernel.OpenProcess.argtypes, kernel.OpenProcess.restype = [w.DWORD, w.BOOL, w.DWORD], w.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)]
    kernel.CloseHandle.argtypes = [w.HANDLE]

    def program(window) -> str:
        pid = w.DWORD()
        user.GetWindowThreadProcessId(window, ctypes.byref(pid))
        process = kernel.OpenProcess(0x1000, False, pid.value)             # PROCESS_QUERY_LIMITED_INFORMATION
        if not process:
            return ""
        path, length = ctypes.create_unicode_buffer(1024), w.DWORD(1024)
        ok = kernel.QueryFullProcessImageNameW(process, 0, path, ctypes.byref(length))
        kernel.CloseHandle(process)
        return path.value.rsplit("\\", 1)[-1].lower() if ok else ""

    found: list[tuple[int, int]] = []                                      # (area, window)

    @each
    def look(window, _) -> bool:
        if user.IsWindowVisible(window) and not user.IsIconic(window) and program(window) in SLICERS:
            box = w.RECT()
            user.GetWindowRect(window, ctypes.byref(box))
            found.append(((box.right - box.left) * (box.bottom - box.top), window))
        return True

    user.EnumWindows(look, 0)
    if not found:
        return None
    info = Info(size=ctypes.sizeof(Info))
    if not user.GetMonitorInfoW(user.MonitorFromWindow(max(found)[1], 2), ctypes.byref(info)):
        return None
    return info.monitor.left, info.monitor.top


def slicer_screen(monitors: list[dict[str, int]]) -> int:
    """The number of the monitor the slicer is on. With no slicer open it stays where it last was, or screen 1."""
    global _seen
    when, corner = _seen
    if time.monotonic() - when > 1:                  # looking through every window each frame would be wasteful
        corner = _slicer_corner() or corner
        _seen = (time.monotonic(), corner)
    return next((i for i, m in enumerate(monitors) if i and (m["left"], m["top"]) == corner), 1)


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
    """One JPEG picture of a monitor, with the mouse pointer drawn on. Screen 0 follows the slicer."""
    # A new grabber per frame: mss handles belong to one thread, and requests run on many.
    with mss.mss() as grabber:
        if screen == 0:
            screen = slicer_screen(grabber.monitors)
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
