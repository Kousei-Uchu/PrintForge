"""Path helpers: normalisation, virtual archive paths, traversal-safe internal names."""
from __future__ import annotations

import os
import re
from pathlib import Path

ARCHIVE_SEP = "!/"
_DRIVE_RE = re.compile(r"^[A-Za-z]:")


def normalize_fs_path(p: str | os.PathLike[str]) -> str:
    """Absolute path without resolving symlinks (keeps the path the scanner actually walked)."""
    return os.path.abspath(os.fspath(p))


def make_virtual_path(physical: str, internal: str | None) -> str:
    """D:\\Downloads\\models.zip!/dragon/dragon.stl ; nested: a.zip!/inner.zip!/x.stl"""
    return physical if not internal else f"{physical}{ARCHIVE_SEP}{internal}"


def safe_internal_path(name: str) -> tuple[str | None, str | None]:
    """Normalise an archive entry name. Returns (normalised, None) or (None, reason)."""
    if "\x00" in name:
        return None, "entry name contains a NUL byte"
    n = name.replace("\\", "/")
    if n.startswith("/") or _DRIVE_RE.match(n):
        return None, "absolute path in archive entry"
    parts = [p for p in n.split("/") if p not in ("", ".")]
    if ".." in parts:
        return None, "path traversal in archive entry"
    if not parts:
        return None, "empty entry name"
    return "/".join(parts), None


def is_within(path: str | os.PathLike[str], roots: list[str] | list[Path]) -> bool:
    """True if path is equal to, or inside, any of the roots (case-insensitive on Windows)."""
    p = os.path.normcase(os.path.abspath(os.fspath(path)))
    for root in roots:
        r = os.path.normcase(os.path.abspath(os.fspath(root)))
        try:
            if os.path.commonpath([p, r]) == r:
                return True
        except ValueError:  # different drives
            continue
    return False
