"""Product image download (allow-listed hosts only) and thumbnail rendering for assets. Both are cached on disk by content hash."""
from __future__ import annotations

import hashlib
import logging
import os
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from sqlalchemy.orm import Session

from app.core.config import AppConfig
from app.core.database import utcnow
from app.models.asset import Asset
from app.models.product import Product
from app.models.visual import AssetThumbnail, ProductImage
from app.services.asset_indexer.archive_scanner import ArchiveLimits, ArchiveScanner, archive_format
from app.services.asset_indexer.formats import FormatRegistry
from app.services.asset_indexer.metadata import MetadataLimits
from app.services.vision import render

log = logging.getLogger("forge.vision")
TRANSPORT: httpx.BaseTransport | None = None  # tests inject a fake network here; None = the real one
IMAGE_TYPES = {"image/jpeg": "jpg", "image/png": "png"}  # Ollama documents base64 images; JPEG/PNG are the safe common subset


def thumb_dir(cfg: AppConfig) -> Path:
    return cfg.data_dir / "thumbnails"


def product_image_dir(cfg: AppConfig) -> Path:
    return cfg.data_dir / "cache" / "product_images"


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def host_allowed(url: str, allowed: list[str], shop_domain: str | None = None) -> tuple[bool, str]:
    """https only, no credentials in the URL, host equal to or a subdomain of an allowed host."""
    try:
        u = urlsplit(url)
    except ValueError:
        return False, "malformed URL"
    if u.scheme != "https":
        return False, "only https image URLs are fetched"
    if u.username or u.password or not u.hostname:
        return False, "URL has credentials or no host"
    host = u.hostname.lower()
    hosts = [h.lower().lstrip(".") for h in allowed] + ([shop_domain.lower()] if shop_domain else [])
    if not any(host == h or host.endswith("." + h) for h in hosts):
        return False, f"host {host} is not in matching.vision.image_allowed_hosts"
    return True, ""


# ------------------------------------------------------------------------------------------------ product images

def ensure_product_image(s: Session, cfg: AppConfig, product: Product,
                         transport: httpx.BaseTransport | None = None) -> ProductImage | None:
    """Download the featured image once. Returns the row (status ok/failed/rejected) or None if the product has no image."""
    meta = product.metadata_json or {}
    url = meta.get("featured_image_url")
    if not url:
        return None
    row = s.get(ProductImage, product.id)
    if row is not None and row.url == url and (row.status == "ok" and row.path and (product_image_dir(cfg) / row.path).exists()
                                               or row.status == "rejected"):
        return row
    v = cfg.matching.vision
    ok, why = host_allowed(url, v.image_allowed_hosts, meta.get("shop"))
    if row is None:
        row = ProductImage(product_id=product.id, url=url, status="failed")
        s.add(row)
    row.url, row.fetched_at = url, utcnow()
    if not ok:
        row.status, row.reason, row.sha256, row.path = "rejected", why, None, None
        return row
    try:
        with httpx.Client(timeout=30, follow_redirects=False, transport=transport or TRANSPORT) as c, c.stream("GET", url) as r:
            if r.status_code != 200:
                raise ValueError(f"HTTP {r.status_code}")
            ctype = r.headers.get("content-type", "").split(";")[0].strip().lower()
            if ctype not in IMAGE_TYPES:
                row.status, row.reason, row.sha256, row.path = "rejected", f"unsupported image type {ctype or 'unknown'} (JPEG/PNG only)", None, None
                return row
            data = bytearray()
            for chunk in r.iter_bytes():
                data += chunk
                if len(data) > v.image_max_bytes:
                    raise ValueError("image larger than matching.vision.image_max_bytes")
    except (httpx.HTTPError, ValueError) as exc:
        row.status, row.reason, row.sha256, row.path = "failed", f"{type(exc).__name__}: {exc}"[:300], None, None
        return row
    sha = hashlib.sha256(bytes(data)).hexdigest()
    rel = f"{sha[:2]}/{sha}.{IMAGE_TYPES[ctype]}"
    _atomic_write(product_image_dir(cfg) / rel, bytes(data))
    row.status, row.sha256, row.path, row.content_type, row.reason = "ok", sha, rel, ctype, None
    return row


def read_product_image(cfg: AppConfig, row: ProductImage) -> bytes:
    return (product_image_dir(cfg) / (row.path or "")).read_bytes()


# ------------------------------------------------------------------------------------------------ asset thumbnails

def open_asset(cfg: AppConfig, registry: FormatRegistry, a: Asset):
    fs = cfg.filesystem
    mlim = MetadataLimits(fs.metadata_max_topology_triangles, fs.metadata_max_components_triangles)
    if a.source_type == "file":
        f = open(a.physical_path, "rb")
        return f, os.fstat(f.fileno()).st_size
    fmt = archive_format(a.physical_path)
    if fmt is None or a.internal_path is None:
        raise render.RenderError("archive format not supported for reading")
    scanner = ArchiveScanner(ArchiveLimits(max_depth=fs.max_archive_depth, max_entry_bytes=fs.archive_max_entry_bytes,
                                           max_nested_bytes=fs.archive_max_nested_bytes), registry, mlim)
    f = scanner.open_entry(a.physical_path, fmt, a.internal_path)
    return f, f.seek(0, 2)


def ensure_thumbnail(s: Session, cfg: AppConfig, registry: FormatRegistry, a: Asset, retry_failed: bool = False) -> AssetThumbnail | None:
    """Render (once per content hash) a PNG thumbnail of the asset. Never touches the original; archive entries are read in memory."""
    if not a.sha256:
        return None
    row = s.get(AssetThumbnail, a.sha256)
    if row is not None and row.renderer_version == render.RENDERER_VERSION:
        if row.status == "ok" and row.path and (thumb_dir(cfg) / row.path).exists():
            return row
        if row.status in ("unsupported",) or (row.status == "failed" and not retry_failed):
            return row
    v = cfg.matching.vision
    if row is None:
        row = AssetThumbnail(sha256=a.sha256, status="failed", renderer_version=render.RENDERER_VERSION)
        s.add(row)
    row.renderer_version, row.source_asset_id, row.created_at = render.RENDERER_VERSION, a.id, utcnow()
    ext = a.extension.lower().lstrip(".")
    if ext not in render.RENDERABLE:
        row.status, row.reason, row.path = "unsupported", f".{ext} files cannot be rendered (STL, OBJ, 3MF only)", None
        return row
    if a.availability_status != "available":
        row.status, row.reason = "failed", "asset is not available"
        return row
    if (a.file_size or 0) > v.render_max_file_bytes:
        row.status, row.reason, row.path = "unsupported", "file larger than matching.vision.render_max_file_bytes", None
        return row
    stream = None
    try:
        stream, size = open_asset(cfg, registry, a)
        png, total, used = render.render_png(stream, ext, size, v.thumbnail_px, v.render_max_triangles)
        rel = f"{a.sha256[:2]}/{a.sha256}.png"
        _atomic_write(thumb_dir(cfg) / rel, png)
        row.status, row.path, row.reason, row.triangles_total, row.triangles_used = "ok", rel, None, total, used
    except (render.RenderError, OSError, ValueError, MemoryError) as exc:
        row.status, row.path, row.reason = "failed", None, f"{type(exc).__name__}: {exc}"[:300]
    except Exception as exc:  # noqa: BLE001 - one bad file must not stop a batch; the reason is recorded
        log.warning("thumbnail failed for asset %s: %s", a.id, exc)
        row.status, row.path, row.reason = "failed", None, f"{type(exc).__name__}: {exc}"[:300]
    finally:
        if stream is not None:
            stream.close()
    return row


def read_thumbnail(cfg: AppConfig, row: AssetThumbnail) -> bytes:
    return (thumb_dir(cfg) / (row.path or "")).read_bytes()
