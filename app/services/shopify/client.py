"""Shopify Admin GraphQL client (synchronous; runs on the sync worker thread).

- API version is pinned through configuration and is part of the URL; "latest" is never used.
- Throttling: Shopify returns extensions.cost.throttleStatus {maximumAvailable, currentlyAvailable,
  restoreRate}. Before each call the client waits until the bucket covers the last observed query cost.
  If Shopify still throttles (HTTP 429, or a GraphQL error whose code/message says THROTTLED),
  the request is retried with the Retry-After header or exponential backoff.
  NOTE: the exact THROTTLED error code is not stated on Shopify's rate-limit page; it is matched
  defensively (code == "THROTTLED" or "throttled" in the message) and must be confirmed against a live store.
- The access token is only ever sent as the X-Shopify-Access-Token header and is never logged,
  included in exceptions, or returned to the frontend.
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from typing import Any, Callable

import httpx

log = logging.getLogger(__name__)

_SHOP_RE = re.compile(r"^[a-z0-9][a-z0-9\-]*$")


class ShopifyError(Exception):
    """Base error. Messages never contain credentials."""

    retryable = False


class ShopifyConfigError(ShopifyError):
    pass


class ShopifyAuthError(ShopifyError):
    pass


class ShopifyThrottled(ShopifyError):
    retryable = True


class ShopifyTransportError(ShopifyError):
    retryable = True


class ShopifyQueryError(ShopifyError):
    def __init__(self, message: str, errors: list[dict[str, Any]] | None = None):
        super().__init__(message)
        self.errors = errors or []

    @property
    def cost_exceeded(self) -> bool:
        return any("max cost" in str(e.get("message", "")).lower() or
                   str((e.get("extensions") or {}).get("code", "")) == "MAX_COST_EXCEEDED"
                   for e in self.errors)


def normalise_shop(value: str) -> str:
    """'My-Store', 'my-store.myshopify.com' or 'https://my-store.myshopify.com/' -> 'my-store'."""
    v = (value or "").strip().lower()
    v = re.sub(r"^https?://", "", v).split("/")[0]
    if v.endswith(".myshopify.com"):
        v = v[: -len(".myshopify.com")]
    if not _SHOP_RE.match(v):
        raise ShopifyConfigError("Shop name must be a myshopify.com subdomain such as 'my-store'")
    return v


@dataclass
class Throttle:
    maximum: float | None = None
    available: float | None = None
    restore_rate: float | None = None


class ShopifyClient:
    def __init__(
        self,
        shop: str,
        access_token: str,
        api_version: str = "2026-10",
        timeout: float = 60.0,
        max_retries: int = 5,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        cancelled: Callable[[], bool] = lambda: False,
    ):
        if not access_token:
            raise ShopifyConfigError("No Shopify access token configured (set SHOPIFY_ACCESS_TOKEN)")
        if not re.match(r"^\d{4}-\d{2}$", api_version):
            raise ShopifyConfigError("api_version must look like 2026-10 (the 'latest' alias is not allowed)")
        self.shop = normalise_shop(shop)
        self.api_version = api_version
        self.url = f"https://{self.shop}.myshopify.com/admin/api/{api_version}/graphql.json"
        self._token = access_token
        self._http = httpx.Client(timeout=timeout, transport=transport, follow_redirects=False)
        self.max_retries = max_retries
        self._sleep = sleep
        self._cancelled = cancelled
        self.throttle = Throttle()
        self._last_cost = 50.0
        self.requests_made = 0
        self.retries = 0
        self.throttle_waits = 0.0

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "ShopifyClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------------

    def _wait_for_budget(self) -> None:
        t = self.throttle
        if t.available is None or not t.restore_rate:
            return
        need = min(self._last_cost, t.maximum or self._last_cost)
        if t.available < need:
            delay = (need - t.available) / t.restore_rate
            self.throttle_waits += delay
            log.info("shopify throttle: waiting %.2fs for query budget", delay)
            self._sleep(delay)
            t.available = need

    def _record_cost(self, body: dict[str, Any]) -> None:
        cost = ((body.get("extensions") or {}).get("cost")) or {}
        ts = cost.get("throttleStatus") or {}
        if ts:
            self.throttle = Throttle(ts.get("maximumAvailable"), ts.get("currentlyAvailable"), ts.get("restoreRate"))
        requested = cost.get("requestedQueryCost")
        if isinstance(requested, (int, float)):
            self._last_cost = float(requested)

    def execute(self, query: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
        """Run a query and return `data`. Raises a ShopifyError subclass on failure."""
        attempt = 0
        while True:
            if self._cancelled():
                raise ShopifyTransportError("cancelled")
            self._wait_for_budget()
            try:
                return self._once(query, variables)
            except ShopifyError as exc:
                attempt += 1
                if not exc.retryable or attempt > self.max_retries:
                    raise
                delay = getattr(exc, "retry_after", None) or min(2 ** attempt, 30)
                self.retries += 1
                log.warning("shopify request retry %d/%d in %.1fs: %s", attempt, self.max_retries, delay, exc)
                self._sleep(delay)

    def _once(self, query: str, variables: dict[str, Any] | None) -> dict[str, Any]:
        self.requests_made += 1
        try:
            resp = self._http.post(
                self.url,
                json={"query": query, "variables": variables or {}},
                headers={"X-Shopify-Access-Token": self._token, "Content-Type": "application/json",
                         "Accept": "application/json"},
            )
        except httpx.HTTPError as exc:  # message deliberately excludes the request (headers hold the token)
            raise ShopifyTransportError(f"{type(exc).__name__} contacting Shopify") from None

        if resp.status_code == 429:
            err = ShopifyThrottled("HTTP 429 from Shopify")
            ra = resp.headers.get("Retry-After")
            try:
                err.retry_after = float(ra) if ra else None  # type: ignore[attr-defined]
            except ValueError:
                err.retry_after = None  # type: ignore[attr-defined]
            raise err
        if resp.status_code in (401, 403):
            raise ShopifyAuthError(f"Shopify rejected the credentials (HTTP {resp.status_code}). "
                                   "Check the access token, shop name and the access scopes (read_products; write_products for write-back).")
        if resp.status_code == 404:
            raise ShopifyConfigError(f"Shopify returned 404: check the shop name and api_version {self.api_version}")
        if resp.status_code >= 500:
            raise ShopifyTransportError(f"Shopify server error HTTP {resp.status_code}")
        if resp.status_code >= 400:
            raise ShopifyQueryError(f"Shopify returned HTTP {resp.status_code}")
        try:
            body = resp.json()
        except ValueError:
            raise ShopifyTransportError("Shopify returned a non-JSON response") from None

        self._record_cost(body)
        errors = body.get("errors")
        if errors:
            errs = errors if isinstance(errors, list) else [{"message": str(errors)}]
            if any(str((e.get("extensions") or {}).get("code", "")).upper() == "THROTTLED"
                   or "throttled" in str(e.get("message", "")).lower() for e in errs):
                self.throttle.available = 0.0
                raise ShopifyThrottled("GraphQL THROTTLED")
            if any(str((e.get("extensions") or {}).get("code", "")).upper() in ("ACCESS_DENIED", "UNAUTHORIZED")
                   for e in errs):
                msgs = "; ".join(str(e.get("message", "")) for e in errs)[:300]
                raise ShopifyAuthError(f"Access denied: {msgs}")
            msgs = "; ".join(str(e.get("message", "")) for e in errs)[:500]
            raise ShopifyQueryError(f"GraphQL error: {msgs}", errs)
        data = body.get("data")
        if data is None:
            raise ShopifyQueryError("Shopify response had no data")
        return data
