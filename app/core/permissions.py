"""Filesystem permission checks. Reads are allow-listed by config; writes are Phase 5."""
from __future__ import annotations

from pathlib import Path

from app.core.config import AppConfig
from app.core.exceptions import PermissionDeniedError
from app.utils.paths import is_within
from app.utils.validation import validate_directory


def resolve_scan_roots(requested: list[str] | None, config: AppConfig) -> list[Path]:
    """Return the validated list of roots to scan.

    - No roots requested: use config.filesystem.scan_roots, else discovered drives.
    - Roots requested: each must exist, and if scan_roots is non-empty each must lie inside it.
    """
    from app.services.asset_indexer.drives import discover_drives

    allowed = [Path(r) for r in config.filesystem.scan_roots]
    if not requested:
        roots = allowed or (discover_drives() if config.filesystem.scan_drives else [])
        if not roots:
            raise PermissionDeniedError(
                "No scan roots configured. Set filesystem.scan_roots or enable filesystem.scan_drives."
            )
        return [Path(r) for r in roots]

    out: list[Path] = []
    for r in requested:
        p = validate_directory(r)
        if allowed and not is_within(p, allowed):
            raise PermissionDeniedError(f"{r} is outside the configured filesystem.scan_roots")
        out.append(p)
    return out
