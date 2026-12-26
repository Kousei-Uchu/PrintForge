"""Archive inspection without extraction.

Archive entries are streamed: hashed on the fly and, when a metadata parser exists, teed into a
SpooledTemporaryFile (memory up to a threshold, then an anonymous temp file) so parsers can seek.
Nothing is ever written to a user-visible location.

Protections: ZIP bombs (compression ratio + total uncompressed budget), entry-count limit, path
traversal, malformed archives, encrypted entries, oversized entries, recursion depth, recursive
archive loops (by content hash). 7Z/RAR are detected but reported as unsupported, never as inspected.
"""
from __future__ import annotations

import io
import lzma
import tarfile
import tempfile
import zipfile
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import BinaryIO, Callable, Iterator

from app.core.exceptions import ArchiveLimitExceeded, EntrySizeExceeded, ScanCancelled
from app.services.asset_indexer.formats import FormatRegistry
from app.services.asset_indexer.hashing import hash_stream
from app.services.asset_indexer.metadata import MetadataLimits, extract_metadata, parser_available
from app.utils.paths import safe_internal_path

import os

SUPPORTED_ARCHIVES = {
    ".zip": "zip", ".tar": "tar", ".tar.gz": "tar", ".tgz": "tar",
    ".tar.bz2": "tar", ".tbz2": "tar", ".tar.xz": "tar", ".txz": "tar",
}
UNSUPPORTED_ARCHIVES = {".7z": "7z", ".rar": "rar"}
_ALL = {**SUPPORTED_ARCHIVES, **UNSUPPORTED_ARCHIVES}
_SUFFIXES_LONGEST_FIRST = sorted(_ALL, key=len, reverse=True)

_ARCHIVE_ERRORS = (
    zipfile.BadZipFile, tarfile.TarError, EOFError, OSError, zlib.error, lzma.LZMAError,
    ValueError, NotImplementedError, RuntimeError, OverflowError,
)

_RATIO_MIN_BYTES = 10 * 1024 * 1024  # only flag high ratios on entries bigger than this


def archive_format(name: str) -> str | None:
    lower = name.lower()
    for suffix in _SUFFIXES_LONGEST_FIRST:
        if lower.endswith(suffix):
            return _ALL[suffix]
    return None


def is_supported_format(fmt: str) -> bool:
    return fmt in ("zip", "tar")


# --------------------------------------------------------------------------- events

@dataclass
class ArchiveOpened:
    chain: tuple[str, ...]
    size: int | None
    sha256: str | None
    fmt: str
    mtime: datetime | None = None


@dataclass
class ArchiveFinished:
    chain: tuple[str, ...]
    status: str  # inspected | malformed | limit_exceeded | unsupported
    error: str | None
    entry_count: int


@dataclass
class AssetFound:
    chain: tuple[str, ...]
    entry_path: str
    size: int
    mtime: datetime | None
    sha256: str
    extension: str
    metadata: dict | None
    metadata_error: str | None = None


@dataclass
class Issue:
    chain: tuple[str, ...]
    entry_path: str | None
    kind: str
    message: str


Event = ArchiveOpened | ArchiveFinished | AssetFound | Issue


@dataclass
class ArchiveLimits:
    max_depth: int = 5
    max_entries: int = 100_000
    max_total_uncompressed: int = 20 * 1024**3
    max_entry_bytes: int = 4 * 1024**3
    max_compression_ratio: int = 1000
    max_nested_bytes: int = 1024**3
    metadata_max_entry_bytes: int = 256 * 1024**2
    hash_chunk: int = 1024**2


@dataclass
class _Budget:
    entries: int = 0
    total_bytes: int = 0


@dataclass
class _EntryInfo:
    name: str
    size: int
    compressed: int | None
    is_dir: bool
    encrypted: bool
    mtime: datetime | None


def _zip_mtime(dt: tuple) -> datetime | None:
    try:
        return datetime(*dt, tzinfo=timezone.utc)  # DOS timestamps have no zone; treated as UTC
    except (ValueError, TypeError):
        return None


class ArchiveScanner:
    def __init__(
        self,
        limits: ArchiveLimits,
        registry: FormatRegistry,
        meta_limits: MetadataLimits,
        cancelled: Callable[[], bool] = lambda: False,
    ):
        self.limits = limits
        self.registry = registry
        self.meta_limits = meta_limits
        self.cancelled = cancelled

    # ------------------------------------------------------------------ public

    def scan(self, source: str | Path | BinaryIO, fmt: str, top_sha256: str | None = None) -> Iterator[Event]:
        """Yield events for everything inside a top-level archive (chain=() is the top-level archive)."""
        ancestors = frozenset([top_sha256]) if top_sha256 else frozenset()
        yield from self._scan(source, fmt, (), 0, ancestors, _Budget())

    def open_entry(self, source: str | Path, fmt: str, internal_path: str) -> BinaryIO:
        """Return a seekable temp-file copy of one entry (walks nested archives). Caller closes it."""
        parts = internal_path.split("!/")
        current: str | Path | BinaryIO = source
        cur_fmt = fmt
        opened: list[BinaryIO] = []
        try:
            for i, part in enumerate(parts):
                found = None
                for info, opener in self._iter_entries(current, cur_fmt):
                    norm, _ = safe_internal_path(info.name)
                    if norm == part and not info.is_dir:
                        if info.size > self.limits.max_entry_bytes:
                            raise ArchiveLimitExceeded("entry exceeds archive_max_entry_bytes")
                        spool = tempfile.SpooledTemporaryFile(max_size=64 * 1024 * 1024)
                        with opener() as s:
                            hash_stream(s, self.limits.hash_chunk, limit=info.size, copy_to=spool)
                        spool.seek(0)
                        found = spool
                        break
                if found is None:
                    raise FileNotFoundError(f"{part} not found in archive")
                if i == len(parts) - 1:
                    return found
                opened.append(found)
                nested_fmt = archive_format(part)
                if nested_fmt is None or not is_supported_format(nested_fmt):
                    raise ValueError(f"{part} is not a supported nested archive")
                current, cur_fmt = found, nested_fmt
            raise FileNotFoundError(internal_path)
        finally:
            for f in opened:
                f.close()

    # ------------------------------------------------------------------ internals

    def _check_cancel(self) -> None:
        if self.cancelled():
            raise ScanCancelled("scan cancelled")

    def _iter_entries(self, source, fmt: str):
        """Yield (entry_info, opener). opener() returns a binary stream valid for this iteration step."""
        if fmt == "zip":
            with zipfile.ZipFile(source) as zf:
                infos = zf.infolist()
                if len(infos) > self.limits.max_entries:
                    raise ArchiveLimitExceeded(f"archive has {len(infos)} entries (limit {self.limits.max_entries})")
                for zi in infos:
                    yield (
                        _EntryInfo(zi.filename, zi.file_size, zi.compress_size, zi.is_dir(),
                                   bool(zi.flag_bits & 0x1), _zip_mtime(zi.date_time)),
                        lambda zi=zi: zf.open(zi),
                    )
        elif fmt == "tar":
            kwargs = {"fileobj": source} if hasattr(source, "read") else {"name": os.fspath(source)}
            with tarfile.open(mode="r:*", **kwargs) as tf:
                for ti in tf:
                    if not ti.isfile():
                        continue  # directories, links and devices are never followed
                    mtime = datetime.fromtimestamp(ti.mtime, tz=timezone.utc) if ti.mtime else None

                    def opener(ti=ti):
                        f = tf.extractfile(ti)
                        if f is None:
                            raise ValueError("tar member is not a regular file")
                        return f

                    yield _EntryInfo(ti.name, ti.size, None, False, False, mtime), opener
        else:
            raise ValueError(f"unsupported archive format {fmt}")

    def _scan(self, source, fmt, chain, depth, ancestors, budget) -> Iterator[Event]:
        count = 0
        lim = self.limits
        try:
            for info, opener in self._iter_entries(source, fmt):
                self._check_cancel()
                budget.entries += 1
                if budget.entries > lim.max_entries:
                    raise ArchiveLimitExceeded(f"more than {lim.max_entries} entries in archive tree")
                if info.is_dir:
                    continue
                count += 1
                norm, problem = safe_internal_path(info.name)
                if norm is None:
                    yield Issue(chain, info.name, "unsafe_path", f"skipped: {problem}")
                    continue
                if info.encrypted:
                    yield Issue(chain, norm, "encrypted_entry", "skipped: entry is encrypted")
                    continue
                if info.size > lim.max_entry_bytes:
                    yield Issue(chain, norm, "entry_too_large",
                                f"skipped: {info.size} bytes exceeds limit {lim.max_entry_bytes}")
                    continue
                budget.total_bytes += info.size
                if budget.total_bytes > lim.max_total_uncompressed:
                    raise ArchiveLimitExceeded(
                        f"total uncompressed size exceeds {lim.max_total_uncompressed} bytes")
                if (info.compressed is not None and info.size >= _RATIO_MIN_BYTES
                        and info.size / max(info.compressed, 1) > lim.max_compression_ratio):
                    yield Issue(chain, norm, "suspicious_compression_ratio",
                                f"skipped: compression ratio above {lim.max_compression_ratio}:1")
                    continue

                nested_fmt = archive_format(norm)
                if nested_fmt is not None:
                    yield from self._nested(info, norm, opener, nested_fmt, chain, depth, ancestors, budget)
                    continue
                ext = os.path.splitext(norm)[1].lower()
                if self.registry.lookup(ext) is not None:
                    yield from self._asset(info, norm, opener, ext, chain)
        except ArchiveLimitExceeded as exc:
            yield ArchiveFinished(chain, "limit_exceeded", str(exc), count)
            return
        except ScanCancelled:
            raise
        except _ARCHIVE_ERRORS as exc:
            yield ArchiveFinished(chain, "malformed", f"{type(exc).__name__}: {exc}", count)
            return
        yield ArchiveFinished(chain, "inspected", None, count)

    def _nested(self, info, norm, opener, nested_fmt, chain, depth, ancestors, budget) -> Iterator[Event]:
        lim = self.limits
        child_chain = chain + (norm,)
        if depth + 1 > lim.max_depth:
            yield Issue(chain, norm, "max_depth_exceeded",
                        f"nested archive not inspected: depth limit {lim.max_depth} reached")
            return
        if not is_supported_format(nested_fmt):
            yield ArchiveOpened(child_chain, info.size, None, nested_fmt, info.mtime)
            yield ArchiveFinished(child_chain, "unsupported", f"{nested_fmt} archives are not inspected", 0)
            return
        if info.size > lim.max_nested_bytes:
            yield Issue(chain, norm, "nested_archive_too_large",
                        f"nested archive not inspected: {info.size} bytes exceeds {lim.max_nested_bytes}")
            return
        spool = tempfile.SpooledTemporaryFile(max_size=64 * 1024 * 1024)
        try:
            try:
                with opener() as s:
                    sha, n = hash_stream(s, lim.hash_chunk, limit=info.size, copy_to=spool)
            except EntrySizeExceeded as exc:
                yield Issue(chain, norm, "size_mismatch", str(exc))
                return
            except _ARCHIVE_ERRORS as exc:
                yield Issue(chain, norm, "entry_read_error", f"{type(exc).__name__}: {exc}")
                return
            if sha in ancestors:
                yield Issue(chain, norm, "archive_loop", "skipped: identical archive already open in this chain")
                return
            spool.seek(0)
            yield ArchiveOpened(child_chain, n, sha, nested_fmt, info.mtime)
            yield from self._scan(spool, nested_fmt, child_chain, depth + 1, ancestors | {sha}, budget)
        finally:
            spool.close()

    def _asset(self, info, norm, opener, ext, chain) -> Iterator[Event]:
        lim = self.limits
        want_meta = parser_available(self.registry, ext) and info.size <= lim.metadata_max_entry_bytes
        spool = tempfile.SpooledTemporaryFile(max_size=32 * 1024 * 1024) if want_meta else None
        try:
            try:
                with opener() as s:
                    sha, n = hash_stream(s, lim.hash_chunk, limit=info.size, copy_to=spool)
            except EntrySizeExceeded as exc:
                yield Issue(chain, norm, "size_mismatch", str(exc))
                return
            except _ARCHIVE_ERRORS as exc:
                yield Issue(chain, norm, "entry_read_error", f"{type(exc).__name__}: {exc}")
                return
            meta: dict | None = None
            meta_err: str | None = None
            if spool is not None:
                spool.seek(0)
                try:
                    meta = extract_metadata(spool, ext, n, self.meta_limits, self.registry)
                except Exception as exc:  # parser failure is recorded on the asset, not swallowed
                    meta_err = f"{type(exc).__name__}: {exc}"
            elif parser_available(self.registry, ext):
                meta = {"inspected": False, "reason": "archive_entry_too_large_for_metadata"}
            else:
                # No parser for this format: extract_metadata returns the explicit "not inspected" record.
                meta = extract_metadata(io.BytesIO(), ext, n, self.meta_limits, self.registry)
            yield AssetFound(chain, norm, n, info.mtime, sha, ext, meta, meta_err)
        finally:
            if spool is not None:
                spool.close()
