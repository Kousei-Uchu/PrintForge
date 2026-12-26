"""What this machine has to spare, and how many workers that allows (D61).

Reading files, hashing and opening zips are limited by the disk and the CPU, not by a graphics card, so the only lever is how many
things run at once. Too few wastes the CPU; too many on a small or busy PC makes everything slower and can run it out of memory.
`plan()` picks a number from the CPU cores and the memory that is free right now, and the owner can always override it in config.yaml.
The Windows memory reader (`GlobalMemoryStatusEx`) has not been run on Windows; if it fails, memory is reported as unknown and only the
CPU count limits the workers."""
from __future__ import annotations

import os
import sys
from typing import Any

from app.core.config import AppConfig

MiB = 1024 * 1024


def cpu_count() -> int:
    return max(1, os.cpu_count() or 1)


def _windows_memory() -> tuple[int, int] | None:
    import ctypes

    class MemoryStatus(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong), ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong), ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

    st = MemoryStatus()
    st.dwLength = ctypes.sizeof(MemoryStatus)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):  # type: ignore[attr-defined]
        return None
    return int(st.ullTotalPhys), int(st.ullAvailPhys)


def _proc_memory() -> tuple[int, int] | None:
    vals: dict[str, int] = {}
    with open("/proc/meminfo", encoding="ascii") as f:
        for line in f:
            k, _, rest = line.partition(":")
            if k in ("MemTotal", "MemAvailable"):
                vals[k] = int(rest.split()[0]) * 1024
    return (vals["MemTotal"], vals["MemAvailable"]) if len(vals) == 2 else None


def _sysconf_memory() -> tuple[int, int] | None:
    page, total = os.sysconf("SC_PAGE_SIZE"), os.sysconf("SC_PHYS_PAGES")
    avail = os.sysconf("SC_AVPHYS_PAGES") if "SC_AVPHYS_PAGES" in os.sysconf_names else None
    return (page * total, page * avail) if avail is not None else None


def memory() -> tuple[int, int] | None:
    """(total, available) bytes of physical memory, or None when this system will not say."""
    for reader in ((_windows_memory,) if sys.platform == "win32" else (_proc_memory, _sysconf_memory)):
        try:
            got = reader()
            if got and got[0] > 0:
                return got
        except Exception:
            continue
    return None


def workers(cfg: AppConfig, configured: int | None = None, *, cap: int = 8, per_worker_mb: int = 64, floor: int = 2, minimum: int = 1) -> int:
    """How many workers to use for one kind of work. `configured` (a setting the owner made) wins, but never above `performance.max_workers`."""
    perf = cfg.performance
    if configured:
        n = configured
    else:
        n = max(floor, min(cap, cpu_count()))              # floor: even one core overlaps waiting on a disk when the work is mostly waiting
        mem = memory()
        if mem is not None:
            spare = mem[1] - perf.reserve_memory_mb * MiB
            n = min(n, max(1, spare // (per_worker_mb * MiB)))
    if perf.max_workers:
        n = min(n, perf.max_workers)
    return max(minimum, int(n))


def plan(cfg: AppConfig) -> dict[str, Any]:
    """What Forge sees and will use; shown in the header chip and returned by /api/health."""
    mem = memory()
    return {
        "cpu_cores": cpu_count(),
        "memory_total_mb": mem[0] // MiB if mem else None,
        "memory_available_mb": mem[1] // MiB if mem else None,
        "reserve_memory_mb": cfg.performance.reserve_memory_mb,
        "max_workers_setting": cfg.performance.max_workers,
        "library_workers": workers(cfg, cfg.library.analyse_workers),
        "hash_workers": hash_workers(cfg),
    }


def hash_workers(cfg: AppConfig) -> int:
    """Files hashed at once during a scan. SHA-256 is CPU-bound on an SSD, so a few help; on a spinning disk more than one can slow it down (set filesystem.hash_workers: 1)."""
    return workers(cfg, cfg.filesystem.hash_workers, cap=4, per_worker_mb=32, floor=1)      # hashing is CPU work: one core gains nothing from two threads
