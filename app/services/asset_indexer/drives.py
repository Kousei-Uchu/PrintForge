"""Discover scannable drives / mount points."""
from __future__ import annotations

import os
import string
from pathlib import Path

_PSEUDO_FS = {
    "proc", "sysfs", "devtmpfs", "devpts", "tmpfs", "cgroup", "cgroup2", "securityfs", "debugfs",
    "tracefs", "overlay", "squashfs", "autofs", "mqueue", "hugetlbfs", "pstore", "bpf", "configfs",
    "fusectl", "binfmt_misc", "ramfs", "nsfs",
}


def discover_drives() -> list[Path]:
    """Windows: all existing fixed/removable/network drive letters. Elsewhere: real mounted filesystems."""
    if os.name == "nt":
        import ctypes

        get_type = ctypes.windll.kernel32.GetDriveTypeW  # type: ignore[attr-defined]
        drives = []
        for letter in string.ascii_uppercase:
            root = f"{letter}:\\"
            # 2 removable, 3 fixed, 4 network. Skip 5 (CD-ROM), 1 (no root), 0 (unknown), 6 (RAM disk).
            if os.path.exists(root) and get_type(root) in (2, 3, 4):
                drives.append(Path(root))
        return drives

    mounts: list[Path] = []
    try:
        with open("/proc/mounts", encoding="utf-8") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 3 and parts[2] not in _PSEUDO_FS and parts[1].startswith("/"):
                    mounts.append(Path(parts[1].replace("\\040", " ")))
    except OSError:
        return [Path("/")]
    return mounts or [Path("/")]
