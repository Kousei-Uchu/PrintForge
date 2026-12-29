"""Filesystem scanner and scan manager.

Design notes
- Incremental: an unchanged file (same path, size, mtime) is not re-hashed; an unchanged archive
  (same size, mtime) is not re-inspected. `full_verify` forces re-hashing and flags content changes
  that happened without a size/mtime change.
- Resumable: progress is committed in batches, so an interrupted scan loses at most one batch and a
  re-run skips everything already indexed (it is incremental by construction).
- Nothing is silently dropped: unreadable directories, unsupported/malformed/oversized archives,
  unsafe entries and hash failures are recorded in `scan_errors`.
- Files that disappear are marked `missing`, files under unreadable locations `inaccessible`, files
  under newly excluded directories `excluded`. Records are never deleted.
- ScanManager is an interim runner (one background thread) until the Phase 6 job engine exists.
"""
from __future__ import annotations

import logging
import os
import threading
from concurrent.futures import Future, ThreadPoolExecutor
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from sqlalchemy import or_, select, update
from app.core import notify
from app.services.scripting import zone
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import FilesystemConfig
from app.core.database import utcnow
from app.core.exceptions import ScanAlreadyRunningError, ScanCancelled
from app.models.asset import Asset
from app.models.audit_log import record_audit
from app.models.scan import Archive, ScanError, ScanRun
from app.services.asset_indexer.archive_scanner import (
    ArchiveFinished, ArchiveLimits, ArchiveOpened, ArchiveScanner, AssetFound, Issue,
    archive_format, is_supported_format,
)
from app.services.asset_indexer.formats import FormatRegistry
from app.services.asset_indexer.hashing import hash_file
from app.services.asset_indexer.metadata import MetadataLimits, extract_metadata, parser_available
from app.utils.paths import ARCHIVE_SEP, is_within, make_virtual_path, normalize_fs_path

log = logging.getLogger(__name__)

_TIME_EPSILON = 0.002  # seconds; tolerance when comparing stored vs filesystem mtimes


def _ts(value: float | None) -> datetime | None:
    if value is None:
        return None
    try:
        return datetime.fromtimestamp(value, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def _same_time(a: datetime | None, b: datetime | None) -> bool:
    if a is None or b is None:
        return a is b
    return abs((a - b).total_seconds()) < _TIME_EPSILON


@dataclass
class ScanStats:
    dirs_scanned: int = 0
    files_seen: int = 0
    assets_new: int = 0
    assets_updated: int = 0
    assets_unchanged: int = 0
    archives_inspected: int = 0
    archives_unchanged: int = 0
    archives_unsupported: int = 0
    files_hashed: int = 0
    bytes_hashed: int = 0
    errors: int = 0
    skipped_links: int = 0
    marked_missing: int = 0
    marked_inaccessible: int = 0
    marked_excluded: int = 0
    current_path: str | None = None


class AssetScanner:
    """Runs one scan to completion against a database. Not thread-safe; one instance per scan."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        fs: FilesystemConfig,
        registry: FormatRegistry,
        cancel_event: threading.Event | None = None,
        hash_workers: int = 1,
    ):
        self._sf = session_factory
        self.hash_workers = max(1, hash_workers)                # files hashed at once (1 = the old one-at-a-time behaviour)
        self.fs = fs
        self.registry = registry
        self.cancel = cancel_event or threading.Event()
        self.meta_limits = MetadataLimits(
            max_topology_triangles=fs.metadata_max_topology_triangles,
            max_components_triangles=fs.metadata_max_components_triangles,
        )
        self.archiver = ArchiveScanner(
            ArchiveLimits(
                max_depth=fs.max_archive_depth,
                max_entries=fs.archive_max_entries,
                max_total_uncompressed=fs.archive_max_total_uncompressed_bytes,
                max_entry_bytes=fs.archive_max_entry_bytes,
                max_compression_ratio=fs.archive_max_compression_ratio,
                max_nested_bytes=fs.archive_max_nested_bytes,
                metadata_max_entry_bytes=fs.metadata_max_archive_entry_bytes,
                hash_chunk=fs.hash_chunk_bytes,
            ),
            registry, self.meta_limits, cancelled=self.cancel.is_set,
        )
        self.stats = ScanStats()
        self._failed_dirs: list[str] = []
        self._failed_roots: list[str] = []
        self._s: Session
        self._run_id = 0
        self._full = False
        self._pending = 0
        self._pool: ThreadPoolExecutor | None = None            # hashes the files of a folder ahead of the walk (D61); the walk itself stays one thread
        self._prehash: dict[str, Future] = {}
        self._excluded = [e.replace("\\", "/").strip("/").lower() for e in fs.excluded_directories if e.strip("/\\")]

    # ------------------------------------------------------------------ entry point

    @notify.announces
    def run(self, run_id: int) -> str:
        """Execute the scan for an existing ScanRun row. Returns the final status."""
        self._run_id = run_id
        session = self._sf()
        self._s = session
        status = "failed"
        error_text: str | None = None
        try:
            run = session.get(ScanRun, run_id)
            assert run is not None, f"ScanRun {run_id} not found"
            self._full = run.mode == "full"
            run.status = "running"
            run.started_at = utcnow()
            session.commit()
            roots = [Path(r) for r in (run.roots_json or [])]
            n_hash = self.hash_workers
            if n_hash > 1:
                self._pool = ThreadPoolExecutor(max_workers=n_hash, thread_name_prefix="hash")

            for root in roots:
                if self.cancel.is_set():
                    break
                if not root.is_dir():
                    self._failed_roots.append(normalize_fs_path(root))
                    self._error(str(root), None, "root_inaccessible", "scan root does not exist or is not readable")
                    continue
                self._walk(root)

            if self.cancel.is_set():
                status = "cancelled"
            else:
                self._reconcile(roots)
                status = "completed"
        except ScanCancelled:
            status = "cancelled"
        except Exception as exc:
            log.exception("scan %s failed", run_id)
            session.rollback()
            status, error_text = "failed", f"{type(exc).__name__}: {exc}"
        finally:
            if self._pool is not None:
                self._pool.shutdown(wait=True, cancel_futures=True)
                self._pool = None
                self._prehash.clear()
            try:
                run = session.get(ScanRun, run_id)
                if run is not None:
                    run.status = status
                    run.error_text = error_text
                    run.finished_at = utcnow()
                    self.stats.current_path = None
                    run.stats_json = asdict(self.stats)
                    record_audit(
                        session, actor_type="background_worker", action="scan.finished",
                        resource_type="scan_run", resource_id=run_id, result={"status": status, **asdict(self.stats)},
                    )
                session.commit()
            finally:
                session.close()
        return status

    # ------------------------------------------------------------------ walking

    def _is_excluded(self, path: str) -> bool:
        norm = "/" + path.replace("\\", "/").strip("/").lower()
        name = norm.rsplit("/", 1)[-1]
        for ex in self._excluded:
            if "/" in ex:
                if (norm + "/").endswith("/" + ex + "/") or ("/" + ex + "/") in (norm + "/"):
                    return True
            elif name == ex:
                return True
        return False

    def _walk(self, root: Path) -> None:
        stack = [Path(normalize_fs_path(root))]
        while stack:
            if self.cancel.is_set():
                return
            directory = stack.pop()
            try:
                with os.scandir(directory) as it:
                    entries = list(it)
            except OSError as exc:
                self._failed_dirs.append(str(directory))
                self._error(str(directory), None, "directory_inaccessible", f"{type(exc).__name__}: {exc}")
                continue
            self.stats.dirs_scanned += 1
            self._prehash_directory(entries)
            for entry in entries:
                if self.cancel.is_set():
                    return
                try:
                    if entry.is_symlink() or entry.is_junction():
                        self.stats.skipped_links += 1
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if not self._is_excluded(entry.path):
                            stack.append(Path(entry.path))
                    elif entry.is_file(follow_symlinks=False):
                        self._handle_file(entry)
                except OSError as exc:
                    self._error(entry.path, None, "entry_inaccessible", f"{type(exc).__name__}: {exc}")

    # ------------------------------------------------------------------ parallel hashing (D61)

    def _prehash_directory(self, entries: list[os.DirEntry]) -> None:
        """Start hashing the files of this folder that will need it, in parallel, before the walk reaches them. Only the hashing runs in the
        pool: every database read and write still happens in the walking thread, in the same order as before. Unchanged files are not hashed."""
        if self._pool is None:
            return
        cands: dict[str, os.DirEntry] = {}
        for e in entries:
            try:
                if e.is_symlink() or e.is_junction() or not e.is_file(follow_symlinks=False):
                    continue
                fmt = archive_format(e.name) if self.fs.scan_archives else None
                if fmt is not None:
                    if not is_supported_format(fmt):
                        continue
                elif self.registry.lookup_filename(e.name) is None:
                    continue
                cands[normalize_fs_path(e.path)] = e
            except OSError:
                continue
        if len(cands) < 2:
            return                                                   # nothing to overlap with
        known: dict[str, tuple] = {}
        paths = list(cands)
        for i in range(0, len(paths), 400):
            chunk = paths[i:i + 400]
            for row in self._s.execute(select(Asset.virtual_path, Asset.sha256, Asset.scan_status, Asset.file_size, Asset.modified_at)
                                       .where(Asset.virtual_path.in_(chunk))):
                known[row[0]] = (row[1], row[2], row[3], row[4])
            for row in self._s.execute(select(Archive.virtual_path, Archive.file_size, Archive.modified_at, Archive.scan_status)
                                       .where(Archive.virtual_path.in_(chunk))):
                known[row[0]] = ("archive", row[3], row[1], row[2])
        for path, e in cands.items():
            try:
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            size, mtime = st.st_size, _ts(st.st_mtime)
            k = known.get(path)
            if k is not None and not self._full:
                if k[0] == "archive":
                    if k[2] == size and _same_time(k[3], mtime) and k[1] != "pending":
                        continue                                      # unchanged archive: not hashed
                elif k[0] is not None and k[1] == "indexed" and k[2] == size and _same_time(k[3], mtime):
                    continue                                          # unchanged file: not hashed
            if size > 0:
                self._prehash[path] = self._pool.submit(hash_file, path, self.fs.hash_chunk_bytes)

    def _hash(self, path: str) -> tuple[str, int]:
        """The sha256 and size of a file: from the folder look-ahead if it was started there, else read now. Errors surface exactly as before."""
        fut = self._prehash.pop(path, None)
        return fut.result() if fut is not None else hash_file(path, self.fs.hash_chunk_bytes)

    def _handle_file(self, entry: os.DirEntry) -> None:
        name = entry.name
        fmt = archive_format(name) if self.fs.scan_archives else None
        if fmt is not None:
            self.stats.current_path = entry.path
            self._handle_archive(entry, fmt)
            return
        info = self.registry.lookup_filename(name)
        if info is None:
            return
        self.stats.current_path = entry.path
        self._handle_loose_asset(entry, info.category)

    # ------------------------------------------------------------------ loose assets

    def _handle_loose_asset(self, entry: os.DirEntry, category: str) -> None:
        self.stats.files_seen += 1
        path = normalize_fs_path(entry.path)
        st = entry.stat(follow_symlinks=False)
        size, mtime = st.st_size, _ts(st.st_mtime)
        ext = os.path.splitext(entry.name)[1].lower()
        existing = self._s.scalar(select(Asset).where(Asset.virtual_path == path))

        unchanged = (
            existing is not None and existing.sha256 is not None and existing.scan_status == "indexed"
            and existing.file_size == size and _same_time(existing.modified_at, mtime)
        )
        if unchanged and not self._full:
            existing.last_seen_scan_id = self._run_id
            existing.availability_status = "available"
            self.stats.assets_unchanged += 1
            self._tick()
            return

        try:
            sha, nbytes = self._hash(path)
        except OSError as exc:
            self._error(path, None, "hash_failed", f"{type(exc).__name__}: {exc}")
            self._upsert_asset(
                existing, virtual_path=path, filename=entry.name, ext=ext, category=category,
                physical_path=path, internal_path=None, archive_id=None, size=size, mtime=mtime,
                fs_created=_birth(st), sha=existing.sha256 if existing else None,
                metadata=existing.metadata_json if existing else None,
                scan_status="hash_failed", scan_error=f"{type(exc).__name__}: {exc}",
                availability="inaccessible",
            )
            return
        self.stats.files_hashed += 1
        self.stats.bytes_hashed += nbytes

        if unchanged and self._full and existing is not None and existing.sha256 != sha:
            self._error(path, None, "integrity_mismatch",
                        f"content changed without size/mtime change (was {existing.sha256}, now {sha})")

        # extract_metadata returns an explicit {"inspected": False, ...} record for unparsed formats.
        meta, meta_err = None, None
        try:
            with open(path, "rb") as f:
                meta = extract_metadata(f, ext, nbytes, self.meta_limits, self.registry)
        except Exception as exc:  # recorded on the asset below, never swallowed
            meta_err = f"{type(exc).__name__}: {exc}"
            self._error(path, None, "metadata_failed", meta_err)
        self._upsert_asset(
            existing, virtual_path=path, filename=entry.name, ext=ext, category=category,
            physical_path=path, internal_path=None, archive_id=None, size=nbytes, mtime=mtime,
            fs_created=_birth(st), sha=sha, metadata=meta,
            scan_status="metadata_failed" if meta_err else "indexed", scan_error=meta_err,
            availability="available",
        )

    # ------------------------------------------------------------------ archives

    def _handle_archive(self, entry: os.DirEntry, fmt: str) -> None:
        path = normalize_fs_path(entry.path)
        st = entry.stat(follow_symlinks=False)
        size, mtime = st.st_size, _ts(st.st_mtime)
        arch = self._s.scalar(select(Archive).where(Archive.virtual_path == path))

        if (arch is not None and not self._full and arch.file_size == size
                and _same_time(arch.modified_at, mtime) and arch.scan_status != "pending"):
            self._touch_archive_tree(path)
            self.stats.archives_unchanged += 1
            self._tick()
            return

        if not is_supported_format(fmt):
            arch = self._upsert_archive(arch, path, path, None, None, fmt, size, mtime, None)
            arch.scan_status = "unsupported"
            arch.error = f"{fmt} archives are detected but not inspected (optional support not implemented)"
            self._error(path, None, "unsupported_archive", arch.error)
            self.stats.archives_unsupported += 1
            self._tick()
            return

        try:
            top_sha, nbytes = self._hash(path)
        except OSError as exc:
            self._error(path, None, "hash_failed", f"{type(exc).__name__}: {exc}")
            return
        self.stats.files_hashed += 1
        self.stats.bytes_hashed += nbytes

        top = self._upsert_archive(arch, path, path, None, None, fmt, size, mtime, top_sha)
        top.scan_status = "pending"
        self._s.flush()
        ids: dict[tuple[str, ...], int] = {(): top.id}

        try:
            for ev in self.archiver.scan(path, fmt, top_sha):
                if isinstance(ev, ArchiveOpened):
                    parent_id = ids.get(ev.chain[:-1])
                    internal = ARCHIVE_SEP.join(ev.chain)
                    existing = self._s.scalar(
                        select(Archive).where(Archive.virtual_path == make_virtual_path(path, internal)))
                    sub = self._upsert_archive(existing, path, make_virtual_path(path, internal), internal,
                                               parent_id, ev.fmt, ev.size, ev.mtime, ev.sha256)
                    sub.scan_status = "pending"
                    self._s.flush()
                    ids[ev.chain] = sub.id
                elif isinstance(ev, ArchiveFinished):
                    a = self._s.get(Archive, ids[ev.chain]) if ev.chain in ids else None
                    if a is not None:
                        a.scan_status, a.error, a.entry_count = ev.status, ev.error, ev.entry_count
                        a.last_indexed_at = utcnow()
                        if ev.status != "inspected":
                            self._error(path, ARCHIVE_SEP.join(ev.chain) or None,
                                        f"archive_{ev.status}", ev.error or ev.status)
                        if ev.status == "unsupported":
                            self.stats.archives_unsupported += 1
                elif isinstance(ev, AssetFound):
                    self._store_archive_asset(path, ev, ids)
                elif isinstance(ev, Issue):
                    self._error(path, ARCHIVE_SEP.join(ev.chain + ((ev.entry_path,) if ev.entry_path else ())) or None,
                                ev.kind, ev.message)
        except ScanCancelled:
            top.scan_status = "pending"  # incomplete: will be re-inspected on the next scan
            self._s.commit()
            raise
        self.stats.archives_inspected += 1
        self._tick(force=True)

    def _store_archive_asset(self, physical: str, ev: AssetFound, ids: dict[tuple[str, ...], int]) -> None:
        self.stats.files_seen += 1
        internal = ARCHIVE_SEP.join(ev.chain + (ev.entry_path,))
        virtual = make_virtual_path(physical, internal)
        info = self.registry.lookup(ev.extension)
        existing = self._s.scalar(select(Asset).where(Asset.virtual_path == virtual))
        self._upsert_asset(
            existing, virtual_path=virtual, filename=ev.entry_path.rsplit("/", 1)[-1], ext=ev.extension,
            category=info.category if info else "unknown", physical_path=physical, internal_path=internal,
            archive_id=ids.get(ev.chain), size=ev.size, mtime=ev.mtime, fs_created=None, sha=ev.sha256,
            metadata=ev.metadata, scan_status="metadata_failed" if ev.metadata_error else "indexed",
            scan_error=ev.metadata_error, availability="available", source_type="archive_entry",
        )

    def _touch_archive_tree(self, physical: str) -> None:
        """Mark an unchanged archive and everything inside it as seen in this run."""
        self._s.execute(
            update(Archive).where(Archive.physical_path == physical).values(last_seen_scan_id=self._run_id))
        res = self._s.execute(
            update(Asset).where(Asset.physical_path == physical, Asset.source_type == "archive_entry")
            .values(last_seen_scan_id=self._run_id, availability_status="available"))
        self.stats.assets_unchanged += res.rowcount or 0
        self.stats.files_seen += res.rowcount or 0

    # ------------------------------------------------------------------ persistence helpers

    def _upsert_archive(self, existing: Archive | None, physical: str, virtual: str, internal: str | None,
                        parent_id: int | None, fmt: str, size: int | None, mtime: datetime | None,
                        sha: str | None) -> Archive:
        a = existing or Archive(virtual_path=virtual, physical_path=physical)
        a.internal_path, a.parent_archive_id, a.format = internal, parent_id, fmt
        a.file_size, a.modified_at, a.sha256 = size, mtime, sha
        a.last_seen_scan_id, a.last_indexed_at = self._run_id, utcnow()
        if existing is None:
            self._s.add(a)
        return a

    def _source(self, physical_path: str) -> dict | None:
        """Download source of the file (the zip's, for an entry inside a zip); one file system question per physical file per scan."""
        cache = self.__dict__.setdefault("_src_cache", {})
        if physical_path not in cache:
            try:
                cache[physical_path] = zone.source_of(physical_path)
            except Exception:                                     # an unreadable stream is never a scan failure
                cache[physical_path] = None
        return cache[physical_path]

    def _upsert_asset(self, existing: Asset | None, *, virtual_path: str, filename: str, ext: str,
                      category: str, physical_path: str, internal_path: str | None, archive_id: int | None,
                      size: int | None, mtime: datetime | None, fs_created: datetime | None, sha: str | None,
                      metadata: dict | None, scan_status: str, scan_error: str | None, availability: str,
                      source_type: str = "file") -> None:
        src = self._source(physical_path)
        if existing is None:
            self._s.add(Asset(
                source_host=src and src["host"], source_url=src and src["url"], referrer_url=src and src["referrer"], source_checked_at=utcnow(),
                virtual_path=virtual_path, filename=filename, extension=ext, category=category,
                physical_path=physical_path, internal_path=internal_path, source_type=source_type,
                archive_id=archive_id, file_size=size, modified_at=mtime, fs_created_at=fs_created,
                sha256=sha, metadata_json=metadata, availability_status=availability,
                scan_status=scan_status, scan_error=scan_error, last_seen_scan_id=self._run_id,
                last_indexed_at=utcnow(),
            ))
            self.stats.assets_new += 1
        else:
            changed = (existing.sha256 != sha or existing.file_size != size
                       or existing.metadata_json != metadata or existing.scan_status != scan_status)
            existing.last_seen_scan_id = self._run_id
            existing.availability_status = availability
            existing.archive_id = archive_id
            existing.file_size, existing.modified_at, existing.fs_created_at = size, mtime, fs_created
            existing.sha256, existing.metadata_json = sha, metadata
            existing.scan_status, existing.scan_error = scan_status, scan_error
            existing.last_indexed_at = utcnow()
            if src or existing.source_checked_at is None:       # a missing stream never wipes what an earlier scan found
                existing.source_host, existing.source_url, existing.referrer_url = (src["host"], src["url"], src["referrer"]) if src else (None, None, None)
            existing.source_checked_at = utcnow()
            self.stats.assets_updated += int(changed)
            self.stats.assets_unchanged += int(not changed)
        self._tick()

    def _error(self, path: str, internal: str | None, kind: str, message: str) -> None:
        self.stats.errors += 1
        self._s.add(ScanError(scan_run_id=self._run_id, path=path, internal_path=internal,
                              kind=kind, message=message[:2000]))
        log.warning("scan %s: %s: %s (%s)", self._run_id, kind, path, message)
        self._tick()

    def _tick(self, force: bool = False) -> None:
        self._pending += 1
        if force or self._pending >= self.fs.db_batch_size:
            self._commit_progress()

    def _commit_progress(self) -> None:
        run = self._s.get(ScanRun, self._run_id)
        if run is not None:
            run.stats_json = asdict(self.stats)
        self._s.commit()
        self._pending = 0

    # ------------------------------------------------------------------ reconciliation

    def _reconcile(self, roots: list[Path]) -> None:
        """Mark assets that were not seen in a completed scan as missing / inaccessible / excluded."""
        self._commit_progress()
        good_roots = [r for r in roots if normalize_fs_path(r) not in self._failed_roots]
        failed_roots = [Path(r) for r in self._failed_roots]
        rows = self._s.execute(
            select(Asset.id, Asset.physical_path, Asset.availability_status).where(
                or_(Asset.last_seen_scan_id != self._run_id, Asset.last_seen_scan_id.is_(None)))
        ).all()
        updates: dict[str, list[int]] = {"missing": [], "inaccessible": [], "excluded": []}
        for asset_id, phys, current in rows:
            if is_within(phys, failed_roots) or is_within(phys, self._failed_dirs):
                new = "inaccessible"
            elif is_within(phys, good_roots):
                new = "excluded" if self._any_ancestor_excluded(phys) else "missing"
            else:
                continue  # outside this scan's scope: leave untouched
            if new != current:
                updates[new].append(asset_id)
        for status, ids in updates.items():
            for i in range(0, len(ids), 500):
                self._s.execute(update(Asset).where(Asset.id.in_(ids[i:i + 500])).values(availability_status=status))
        self.stats.marked_missing = len(updates["missing"])
        self.stats.marked_inaccessible = len(updates["inaccessible"])
        self.stats.marked_excluded = len(updates["excluded"])
        self._commit_progress()

    def _any_ancestor_excluded(self, path: str) -> bool:
        p = Path(path).parent
        while True:
            if self._is_excluded(str(p)):
                return True
            if p.parent == p:
                return False
            p = p.parent


def _birth(st: os.stat_result) -> datetime | None:
    return _ts(getattr(st, "st_birthtime", None))


# --------------------------------------------------------------------------- manager

class ScanManager:
    """Starts scans on a background thread; at most one at a time."""

    def __init__(self, session_factory: sessionmaker[Session], fs: FilesystemConfig, registry: FormatRegistry,
                 hash_workers: Callable[[], int] | int = 1):
        self._sf = session_factory
        self._hash_workers = hash_workers                      # a number, or a function asked at the start of each scan (free memory changes)
        self._fs = fs
        self._registry = registry
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._cancel = threading.Event()
        self._current_id: int | None = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def current_run_id(self) -> int | None:
        return self._current_id if self.running else None

    def start(self, roots: list[Path], full_verify: bool = False, actor_type: str = "user",
              actor_id: str | None = None) -> int:
        with self._lock:
            if self.running:
                raise ScanAlreadyRunningError(f"scan {self._current_id} is already running")
            with self._sf() as s:
                run = ScanRun(status="queued", mode="full" if full_verify else "incremental",
                              roots_json=[normalize_fs_path(r) for r in roots], stats_json=asdict(ScanStats()))
                s.add(run)
                s.flush()
                record_audit(s, actor_type=actor_type, actor_id=actor_id, action="scan.started",
                             resource_type="scan_run", resource_id=run.id,
                             operation={"roots": run.roots_json, "mode": run.mode})
                s.commit()
                run_id = run.id
            self._cancel = threading.Event()
            self._current_id = run_id
            n_hash = self._hash_workers() if callable(self._hash_workers) else self._hash_workers
            scanner = AssetScanner(self._sf, self._fs, self._registry, self._cancel, hash_workers=n_hash)
            self._thread = threading.Thread(target=scanner.run, args=(run_id,), name=f"scan-{run_id}", daemon=True)
            self._thread.start()
            return run_id

    def cancel(self, run_id: int) -> bool:
        if self.running and self._current_id == run_id:
            self._cancel.set()
            return True
        return False

    def wait(self, timeout: float | None = None) -> bool:
        """Block until the current scan finishes. Returns True if no scan is running."""
        t = self._thread
        if t is not None:
            t.join(timeout)
        return not self.running

    def recover_interrupted(self) -> int:
        """At startup: any run left queued/running by a previous process was interrupted."""
        with self._sf() as s:
            runs = s.scalars(select(ScanRun).where(ScanRun.status.in_(("queued", "running")))).all()
            for r in runs:
                r.status = "interrupted"
                r.finished_at = utcnow()
                r.error_text = "Application stopped while the scan was running; re-run to continue incrementally."
                record_audit(s, actor_type="background_worker", action="scan.interrupted",
                             resource_type="scan_run", resource_id=r.id)
            s.commit()
            return len(runs)
