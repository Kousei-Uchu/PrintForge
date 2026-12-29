"""Shopify catalogue synchronisation.

- Cursor pagination, one request status at a time (ACTIVE, DRAFT, ARCHIVED, UNLISTED), so no reliance on how
  Shopify's search treats a missing status filter.
- Incremental: `updated_at:>='<watermark>'` with sortKey UPDATED_AT. The watermark is the newest
  shopify_updated_at already stored minus an overlap window; upserts are idempotent so overlap is harmless.
  A full sync (or an empty catalogue) has no watermark.
- Global IDs (gid://shopify/...) are the identity. SKUs are stored but never relied on.
- Rows are never deleted. After a completed FULL sync, products that were not returned are marked
  remote_state='missing'; variants that disappeared from a fetched product are marked 'missing' in any mode.
- Page size halves automatically if Shopify rejects a query for exceeding the maximum cost.
- Shopify is only ever read here. No write scope is used or required.
"""
from __future__ import annotations

import logging
import os
import threading
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Callable

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.core import notify
from app.core.config import ShopifyConfig
from app.core.database import utcnow
from app.core.exceptions import ForgeError, ScanAlreadyRunningError
from app.models.audit_log import record_audit
from app.models.product import Product, ShopifySyncRun, Variant
from app.services.shopify.client import (
    ShopifyClient, ShopifyConfigError, ShopifyError, ShopifyQueryError, normalise_shop,
)
from app.services.shopify.queries import PRODUCT_VARIANTS_PAGE, PRODUCTS_PAGE, SHOP_QUERY, STATUSES

log = logging.getLogger(__name__)


class SyncCancelled(ForgeError):
    code = "sync_cancelled"


def load_credentials(cfg: ShopifyConfig, environ: dict[str, str] | None = None) -> tuple[str, str]:
    """(shop, token) from config/environment. Raises ShopifyConfigError with an actionable message."""
    env = os.environ if environ is None else environ
    shop = cfg.shop or env.get("SHOPIFY_SHOP")
    token = env.get("SHOPIFY_ACCESS_TOKEN")
    if not shop:
        raise ShopifyConfigError("No shop configured: set shopify.shop in config.yaml or the SHOPIFY_SHOP variable")
    if not token:
        raise ShopifyConfigError("No access token: set the SHOPIFY_ACCESS_TOKEN environment variable (.env)")
    return normalise_shop(shop), token


def make_client(cfg: ShopifyConfig, cancelled: Callable[[], bool] = lambda: False,
                environ: dict[str, str] | None = None, **kwargs: Any) -> ShopifyClient:
    shop, token = load_credentials(cfg, environ)
    return ShopifyClient(shop, token, cfg.api_version, timeout=cfg.request_timeout,
                         max_retries=cfg.max_retries, cancelled=cancelled, **kwargs)


def _dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None


def _money(value: Any) -> Decimal | None:
    try:
        return None if value is None else Decimal(str(value))
    except InvalidOperation:
        return None


@dataclass
class SyncStats:
    products_seen: int = 0
    products_new: int = 0
    products_updated: int = 0
    products_unchanged: int = 0
    variants_seen: int = 0
    variants_new: int = 0
    variants_marked_missing: int = 0
    products_marked_missing: int = 0
    pages: int = 0
    requests: int = 0
    retries: int = 0
    throttle_wait_seconds: float = 0.0
    page_size: int = 0
    current_status: str | None = None


class ShopifySynchroniser:
    def __init__(self, session_factory: sessionmaker[Session], cfg: ShopifyConfig,
                 client_factory: Callable[[Callable[[], bool]], ShopifyClient] | None = None,
                 cancel_event: threading.Event | None = None):
        self._sf = session_factory
        self.cfg = cfg
        self.cancel = cancel_event or threading.Event()
        self._client_factory = client_factory or (lambda c: make_client(cfg, c))
        self.stats = SyncStats(page_size=cfg.page_size)
        self._s: Session
        self._currency: str | None = None

    # ------------------------------------------------------------------ run

    @notify.announces
    def run(self, run_id: int) -> str:
        session = self._s = self._sf()
        status, error_text = "failed", None
        client: ShopifyClient | None = None
        try:
            run = session.get(ShopifySyncRun, run_id)
            assert run is not None
            run.status, run.started_at = "running", utcnow()
            session.commit()
            started = run.started_at

            client = self._client_factory(self.cancel.is_set)
            run.api_version, run.shop = client.api_version, client.shop
            shop = client.execute(SHOP_QUERY)["shop"]
            self._currency = shop.get("currencyCode")
            session.commit()

            full = run.mode == "full"
            watermark = None if full else self._watermark()
            run.watermark = watermark
            session.commit()

            for st in STATUSES:
                self.stats.current_status = st
                self._sync_status(client, st, watermark)
            if full:
                self._mark_missing_products(started)
            status = "completed"
        except SyncCancelled:
            status = "cancelled"
        except ShopifyError as exc:
            session.rollback()
            if self.cancel.is_set():
                status = "cancelled"
            else:
                status, error_text = "failed", f"{type(exc).__name__}: {exc}"
        except Exception as exc:
            log.exception("shopify sync %s failed", run_id)
            session.rollback()
            status, error_text = "failed", f"{type(exc).__name__}: {exc}"
        finally:
            try:
                if client is not None:
                    self.stats.requests, self.stats.retries = client.requests_made, client.retries
                    self.stats.throttle_wait_seconds = round(client.throttle_waits, 2)
                    client.close()
                self.stats.current_status = None
                run = session.get(ShopifySyncRun, run_id)
                if run is not None:
                    run.status, run.error_text, run.finished_at = status, error_text, utcnow()
                    run.stats_json = asdict(self.stats)
                    record_audit(session, actor_type="external_sync", action="shopify.sync.finished",
                                 resource_type="shopify_sync_run", resource_id=run_id,
                                 result={"status": status, **asdict(self.stats)})
                session.commit()
            finally:
                session.close()
        return status

    # ------------------------------------------------------------------ helpers

    def _watermark(self) -> datetime | None:
        newest = self._s.scalar(select(func.max(Product.shopify_updated_at)))
        if newest is None:
            return None
        return newest - timedelta(seconds=self.cfg.incremental_overlap_seconds)

    def _sync_status(self, client: ShopifyClient, status: str, watermark: datetime | None) -> None:
        q = f"status:{status.lower()}"
        if watermark is not None:
            q += f" AND updated_at:>='{watermark.strftime('%Y-%m-%dT%H:%M:%SZ')}'"
        after: str | None = None
        size = self.stats.page_size
        while True:
            if self.cancel.is_set():
                raise SyncCancelled("cancelled")
            try:
                data = client.execute(PRODUCTS_PAGE, {"first": size, "after": after, "query": q,
                                                      "variantsFirst": self.cfg.variants_page_size})
            except ShopifyQueryError as exc:
                if exc.cost_exceeded and size > 1:
                    size = max(1, size // 2)
                    self.stats.page_size = size
                    log.warning("shopify query cost exceeded; page size reduced to %d", size)
                    continue
                raise
            conn = data["products"]
            self.stats.pages += 1
            for node in conn["nodes"]:
                self._store_product(client, node)
            self._s.commit()
            page = conn["pageInfo"]
            if not page["hasNextPage"]:
                return
            after = page["endCursor"]

    def _store_product(self, client: ShopifyClient, node: dict[str, Any]) -> None:
        s = self._s
        self.stats.products_seen += 1
        gid = node["id"]
        updated = _dt(node.get("updatedAt"))
        p = s.scalar(select(Product).where(Product.shopify_gid == gid))
        image = (((node.get("featuredMedia") or {}).get("preview") or {}).get("image")) or {}
        meta = {
            "description_html": node.get("descriptionHtml"),
            "options": node.get("options") or [],
            "featured_image_url": image.get("url"),
            "featured_image_alt": image.get("altText"),
            "shop": client.shop,
        }
        fields = dict(title=node.get("title") or "", handle=node.get("handle"), description=node.get("description"),
                      vendor=node.get("vendor"), product_type=node.get("productType"), status=node.get("status"),
                      tags_json=node.get("tags") or [], metadata_json=meta,
                      collections_json=[{"id": c.get("id"), "handle": c.get("handle"), "title": c.get("title")}
                                        for c in ((node.get("collections") or {}).get("nodes") or [])], shopify_updated_at=updated)
        if p is None:
            p = Product(shopify_gid=gid, **fields)
            s.add(p)
            s.flush()
            self.stats.products_new += 1
        else:
            changed = (p.shopify_updated_at != updated or p.remote_state != "present"
                       or p.title != fields["title"] or p.status != fields["status"])
            for k, v in fields.items():
                setattr(p, k, v)
            self.stats.products_updated += int(changed)
            self.stats.products_unchanged += int(not changed)
        p.remote_state = "present"
        p.last_synced_at = utcnow()

        variants = list(node["variants"]["nodes"])
        page = node["variants"]["pageInfo"]
        while page["hasNextPage"]:
            if self.cancel.is_set():
                raise SyncCancelled("cancelled")
            more = client.execute(PRODUCT_VARIANTS_PAGE, {"id": gid, "first": self.cfg.variants_page_size,
                                                          "after": page["endCursor"]})
            conn = (more.get("product") or {}).get("variants") or {"nodes": [], "pageInfo": {"hasNextPage": False}}
            variants += conn["nodes"]
            page = conn["pageInfo"]
        self._store_variants(p, variants)

    def _store_variants(self, p: Product, nodes: list[dict[str, Any]]) -> None:
        s = self._s
        existing = {v.shopify_gid: v for v in s.scalars(select(Variant).where(Variant.product_id == p.id))}
        seen: set[str] = set()
        for n in nodes:
            gid = n["id"]
            seen.add(gid)
            self.stats.variants_seen += 1
            v = existing.get(gid) or s.scalar(select(Variant).where(Variant.shopify_gid == gid))  # variant moved product?
            fields = dict(product_id=p.id, sku=(n.get("sku") or None), title=n.get("title"),
                          position=n.get("position"), price=_money(n.get("price")), currency=self._currency,
                          options_json=n.get("selectedOptions") or [], shopify_updated_at=_dt(n.get("updatedAt")),
                          remote_state="present", **_weight_fields(n))
            if v is None:
                s.add(Variant(shopify_gid=gid, **fields))
                self.stats.variants_new += 1
            else:
                for k, val in fields.items():
                    setattr(v, k, val)
        gone = [v for g, v in existing.items() if g not in seen and v.remote_state != "missing"]
        for v in gone:
            v.remote_state = "missing"
        self.stats.variants_marked_missing += len(gone)

    def _mark_missing_products(self, started: datetime) -> None:
        gone_ids = list(self._s.scalars(
            select(Product.id).where(Product.remote_state == "present", Product.last_synced_at < started)))
        for i in range(0, len(gone_ids), 500):
            chunk = gone_ids[i:i + 500]
            self._s.execute(update(Product).where(Product.id.in_(chunk)).values(remote_state="missing"))
            # A missing product's variants are missing too, so they never look live to later phases.
            res = self._s.execute(update(Variant).where(Variant.product_id.in_(chunk),
                                                        Variant.remote_state == "present")
                                  .values(remote_state="missing"))
            self.stats.variants_marked_missing += res.rowcount or 0
        self.stats.products_marked_missing = len(gone_ids)
        self._s.commit()


_WEIGHT_UNITS = ("GRAMS", "KILOGRAMS", "OUNCES", "POUNDS")


def _weight_fields(node: dict[str, Any]) -> dict[str, Any]:
    """inventoryItem.measurement.weight -> (weight_value, weight_unit); anything missing or unexpected is stored as null."""
    w = (((node.get("inventoryItem") or {}).get("measurement") or {}).get("weight")) or {}
    unit = w.get("unit")
    try:
        value = Decimal(str(w["value"])) if w.get("value") is not None else None
    except (InvalidOperation, ValueError):
        value = None
    if unit not in _WEIGHT_UNITS or value is None or value < 0:
        return {"weight_value": None, "weight_unit": None}
    return {"weight_value": value, "weight_unit": unit}


class SyncManager:
    """At most one sync at a time, on a background thread (interim until the Phase 6 job engine)."""

    def __init__(self, session_factory: sessionmaker[Session], cfg: ShopifyConfig,
                 client_factory: Callable[[Callable[[], bool]], ShopifyClient] | None = None):
        self._sf, self._cfg, self._client_factory = session_factory, cfg, client_factory
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._cancel = threading.Event()
        self._current: int | None = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, full: bool = False, actor_type: str = "user") -> int:
        with self._lock:
            if self.running:
                raise ScanAlreadyRunningError(f"Shopify sync {self._current} is already running")
            if self._client_factory is None:
                load_credentials(self._cfg)  # fail fast with a clear message before creating a run
            with self._sf() as s:
                run = ShopifySyncRun(status="queued", mode="full" if full else "incremental",
                                     stats_json=asdict(SyncStats()))
                s.add(run)
                s.flush()
                record_audit(s, actor_type=actor_type, action="shopify.sync.started",
                             resource_type="shopify_sync_run", resource_id=run.id, operation={"mode": run.mode})
                s.commit()
                run_id = run.id
            self._cancel = threading.Event()
            self._current = run_id
            sync = ShopifySynchroniser(self._sf, self._cfg, self._client_factory, self._cancel)
            self._thread = threading.Thread(target=sync.run, args=(run_id,), name=f"shopify-sync-{run_id}", daemon=True)
            self._thread.start()
            return run_id

    def cancel(self, run_id: int) -> bool:
        if self.running and self._current == run_id:
            self._cancel.set()
            return True
        return False

    def wait(self, timeout: float | None = None) -> bool:
        if self._thread is not None:
            self._thread.join(timeout)
        return not self.running

    def recover_interrupted(self) -> int:
        with self._sf() as s:
            runs = s.scalars(select(ShopifySyncRun).where(ShopifySyncRun.status.in_(("queued", "running")))).all()
            for r in runs:
                r.status, r.finished_at = "interrupted", utcnow()
                r.error_text = "Application stopped during the sync; run it again (incremental syncs are idempotent)."
                record_audit(s, actor_type="background_worker", action="shopify.sync.interrupted",
                             resource_type="shopify_sync_run", resource_id=r.id)
            s.commit()
            return len(runs)
