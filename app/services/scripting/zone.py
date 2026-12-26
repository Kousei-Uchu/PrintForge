"""Where a file was downloaded from (D60): the Windows 'Mark of the Web'.

Windows (NTFS) stores a small hidden stream called `Zone.Identifier` with a downloaded file: the page it came from (ReferrerUrl) and the address of the
file itself (HostUrl). Browsers write it; copying to a FAT or exFAT drive, extracting from some zip tools, or cloud sync can drop it. For a file inside a
zip the zip's own stream is used (the zip is what was downloaded). Read only.

Also read (D74) on macOS (`com.apple.metadata:kMDItemWhereFroms`, the download address and page) and on Linux (`user.xdg.origin.url`,
`user.xdg.referrer.url`), so the answer is stored with each file when it is indexed and can be filtered on.
"""
from __future__ import annotations

import os
import plistlib
import subprocess
import sys
from typing import Any
from urllib.parse import urlparse

IS_WINDOWS = os.name == "nt"


def parse_zone(text: str) -> dict[str, Any] | None:
    """The fields of a Zone.Identifier stream: {zone_id, host_url, referrer_url, host}. `host` is the website the file came from."""
    vals: dict[str, str] = {}
    for ln in text.splitlines():
        if "=" in ln and not ln.strip().startswith("["):
            k, _, v = ln.partition("=")
            vals[k.strip().lower()] = v.strip()
    if not vals:
        return None
    host_url, ref = vals.get("hosturl"), vals.get("referrerurl")
    host = None
    for u in (ref, host_url):
        if u:
            try:
                host = (urlparse(u).hostname or "").lower() or None
            except ValueError:
                host = None
            if host:
                break
    try:
        zone = int(vals["zoneid"]) if "zoneid" in vals else None
    except ValueError:
        zone = None
    return {"zone_id": zone, "host_url": host_url, "referrer_url": ref, "host": host}


def _read_ads(path: str) -> str | None:
    if not IS_WINDOWS:
        return None
    try:
        with open(path + ":Zone.Identifier", "r", encoding="utf-8", errors="replace") as f:
            return f.read(8192)
    except OSError:
        return None


def zone_of(path: str) -> dict[str, Any] | None:
    text = _read_ads(path)
    return parse_zone(text) if text else None


def _mac_where_froms(path: str) -> list[str]:
    try:
        raw = subprocess.run(["xattr", "-px", "com.apple.metadata:kMDItemWhereFroms", path], capture_output=True, text=True, timeout=5)
        if raw.returncode:
            return []
        vals = plistlib.loads(bytes.fromhex("".join(raw.stdout.split())))
        return [v for v in vals if isinstance(v, str)]
    except (OSError, subprocess.SubprocessError, ValueError, plistlib.InvalidFileException):
        return []


def _host(url: str | None) -> str | None:
    if not url:
        return None
    try:
        return (urlparse(url).hostname or "").lower().removeprefix("www.") or None
    except ValueError:
        return None


def source_of(path: str) -> dict[str, Any] | None:
    """Where a file came from on any system: {host, url, referrer} (host without a leading "www."), or None if the file system says nothing.

    Windows: Zone.Identifier (the page, else the file address). macOS: the WhereFroms list is [file address, page]. Linux: xdg attributes."""
    url = ref = None
    if IS_WINDOWS:
        z = zone_of(path)
        if z:
            url, ref = z.get("host_url"), z.get("referrer_url")
    elif sys.platform == "darwin":
        froms = _mac_where_froms(path)
        url, ref = (froms + [None, None])[:2]
    elif hasattr(os, "getxattr"):
        try:
            url = os.getxattr(path, "user.xdg.origin.url").decode("utf-8", "replace") or None
            ref = os.getxattr(path, "user.xdg.referrer.url").decode("utf-8", "replace") or None
        except OSError:
            pass
    host = _host(ref) or _host(url)
    return {"host": host, "url": url, "referrer": ref} if (host or url or ref) else None
