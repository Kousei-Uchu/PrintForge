"""Input validation helpers shared by API routes and (later) agent tools."""
from __future__ import annotations

import os
from pathlib import Path

from app.core.exceptions import PermissionDeniedError


def validate_directory(path: str) -> Path:
    if not path or "\x00" in path:
        raise PermissionDeniedError("Invalid path")
    p = Path(os.path.abspath(path))
    if not p.is_dir():
        raise PermissionDeniedError(f"Not an accessible directory: {path}")
    return p
