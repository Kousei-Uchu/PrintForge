"""Incremental SHA-256 hashing of files and streams (never loads a whole file into memory)."""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import BinaryIO

from app.core.exceptions import EntrySizeExceeded

DEFAULT_CHUNK = 1024 * 1024


def hash_stream(
    stream: BinaryIO,
    chunk_size: int = DEFAULT_CHUNK,
    limit: int | None = None,
    copy_to: BinaryIO | None = None,
) -> tuple[str, int]:
    """Hash a binary stream. Returns (hex sha256, bytes_read).

    limit:   raise EntrySizeExceeded if more than this many bytes are produced
             (guards against archive entries that lie about their size).
    copy_to: optionally tee every chunk to another writable stream.
    """
    h = hashlib.sha256()
    total = 0
    while True:
        chunk = stream.read(chunk_size)
        if not chunk:
            break
        total += len(chunk)
        if limit is not None and total > limit:
            raise EntrySizeExceeded(f"Entry produced more than the declared/allowed {limit} bytes")
        h.update(chunk)
        if copy_to is not None:
            copy_to.write(chunk)
    return h.hexdigest(), total


def hash_file(path: str | Path, chunk_size: int = DEFAULT_CHUNK) -> tuple[str, int]:
    with open(path, "rb") as f:
        return hash_stream(f, chunk_size)
