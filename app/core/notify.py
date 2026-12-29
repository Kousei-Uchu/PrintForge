"""Background work says here that it changed something, so open windows hear of it (see app/api/routes/changes.py)."""
from __future__ import annotations

import functools
from collections.abc import Callable

_listener: Callable[[], None] | None = None


def listen(listener: Callable[[], None]) -> None:
    global _listener
    _listener = listener


def notify() -> None:
    if _listener is not None:
        _listener()


def announces(work: Callable) -> Callable:
    """Call notify() when the wrapped piece of background work ends, however it ends."""
    @functools.wraps(work)
    def run(*args, **kwargs):
        try:
            return work(*args, **kwargs)
        finally:
            notify()
    return run
