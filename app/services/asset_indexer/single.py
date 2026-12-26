"""Index ONE file the owner points at (D74), without scanning its folder and without marking anything else missing."""
from __future__ import annotations

import os
from dataclasses import asdict
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import FilesystemConfig
from app.core.database import utcnow
from app.core.exceptions import InvalidOperationError, PermissionDeniedError
from app.models.asset import Asset
from app.models.scan import ScanRun
from app.services.asset_indexer.formats import FormatRegistry
from app.services.asset_indexer.scanner import AssetScanner, ScanStats
from app.utils.paths import is_within, normalize_fs_path


def find_by_path(s: Session, path: str) -> Asset | None:
    p = normalize_fs_path(path)
    return s.scalar(select(Asset).where(Asset.virtual_path == p)) or s.scalar(select(Asset).where(Asset.physical_path == p, Asset.source_type == "file"))


def index_file(sf: sessionmaker[Session], fs: FilesystemConfig, registry: FormatRegistry, path: str) -> int:
    """Add (or refresh) the one file at `path` and return its asset id. Only files inside the allowed scan roots are read."""
    p = Path(path.strip().strip('"')).expanduser()
    if not p.is_file():
        raise InvalidOperationError(f"there is no file at {path}")
    allowed = [Path(r) for r in fs.scan_roots]
    if allowed and not is_within(p, allowed):
        raise PermissionDeniedError(f"{p} is outside the folders Forge may read (filesystem.scan_roots). Add its folder there first.")
    if registry.lookup_filename(p.name) is None:
        raise InvalidOperationError(f"Forge does not index {p.suffix or 'this kind of'} files")
    with sf() as s:
        run = ScanRun(status="running", mode="single", roots_json=[normalize_fs_path(p)], stats_json=asdict(ScanStats()), started_at=utcnow())
        s.add(run)
        s.flush()
        scanner = AssetScanner(sf, fs, registry)
        scanner._s, scanner._run_id, scanner._full = s, run.id, True
        entry = next(e for e in os.scandir(p.parent) if e.name == p.name)
        scanner._handle_file(entry)
        run.status, run.finished_at, run.stats_json = "completed", utcnow(), asdict(scanner.stats)
        s.commit()
        a = find_by_path(s, str(p))
        if a is None:
            raise InvalidOperationError("Forge could not index that file; see the scan errors")
        return a.id
