"""Fetching catalogues over HTTP (httpx). Network only; parsing lives in `parse`.

Both fetchers cache every response on disk and reuse it while it is younger than `max_age_s`, so an interrupted crawl resumes and a rerun within the
window makes no requests. They are polite: a delay between requests, retries with back-off on 429/5xx, and a cancel hook.
Not run against the live stores from the build sandbox (the Bambu one was checked offline against responses saved from a real crawl).
"""
from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote

import httpx

from app.core.exceptions import ForgeError

log = logging.getLogger("forge.catalogue")
USER_AGENT = "Mozilla/5.0 (compatible; Forge/0.41 local 3D-print production tool; reading public product listings)"
Progress = Callable[[str, float | None], None]


class CatalogueError(ForgeError):
    code = "catalogue_error"


class CatalogueCancelled(ForgeError):
    code = "catalogue_cancelled"


def safe_name(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", value).strip("_") or "item"


class Http:
    """A small wrapper: cached JSON GET/POST with retry, delay and cancel."""

    def __init__(self, client: httpx.Client, *, delay: float, max_age_s: float, refresh: bool, sleep: Callable[[float], None] = time.sleep,
                 cancelled: Callable[[], bool] | None = None):
        self.client, self.delay, self.max_age_s, self.refresh, self.sleep = client, max(0.0, delay), max_age_s, refresh, sleep
        self.cancelled = cancelled or (lambda: False)

    def check(self) -> None:
        if self.cancelled():
            raise CatalogueCancelled("the catalogue refresh was cancelled")

    def fresh(self, path: Path) -> bool:
        return path.exists() and not self.refresh and (time.time() - path.stat().st_mtime) < self.max_age_s

    def json(self, path: Path, method: str, url: str, *, params: dict | None = None, body: dict | None = None) -> Any:
        self.check()
        if self.fresh(path):
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
        last: Exception | None = None
        for attempt in range(5):
            try:
                resp = self.client.request(method, url, params=params, json=body)
            except (httpx.ConnectError, httpx.TimeoutException) as exc:
                last = exc
                self.sleep(min(2 ** (attempt + 1), 30))
                continue
            if resp.status_code in (429, 500, 502, 503, 504):
                try:
                    wait = float(resp.headers.get("Retry-After") or 0)
                except ValueError:
                    wait = 0
                last = CatalogueError(f"HTTP {resp.status_code} from {url}")
                self.sleep(min(wait or 2 ** (attempt + 1), 60))
                continue
            if resp.status_code in (401, 403):
                raise CatalogueError(f"{url} answered HTTP {resp.status_code}: the site refused the request (bot protection, or the feed is switched off)")
            if resp.status_code >= 400:
                raise CatalogueError(f"{url} answered HTTP {resp.status_code}")
            try:
                data = resp.json()
            except ValueError as exc:
                raise CatalogueError(f"{url} did not return JSON") from exc
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            tmp.replace(path)
            if self.delay:
                self.sleep(self.delay)
            return data
        raise CatalogueError(f"could not fetch {url}: {last}")


def make_client(transport: httpx.BaseTransport | None = None, timeout: float = 40.0, headers: dict | None = None) -> httpx.Client:
    return httpx.Client(transport=transport, timeout=timeout, headers={"Accept": "application/json", "Accept-Language": "en-AU,en;q=0.9",
                                                                       "User-Agent": USER_AGENT, **(headers or {})}, follow_redirects=True)


# ---------------------------------------------------------------------------------------------------------------- Shopify


def fetch_shopify_products(http: Http, base_url: str, cache_dir: Path, *, limit: int = 250, max_pages: int = 200,
                           progress: Progress | None = None) -> list[dict]:
    """Every product from `<base_url>/products.json`, paginated the usual Shopify way (?limit=250&page=N) until an empty page, or a page made
    only of products already seen (a store that ignores ?page)."""
    limit = max(1, min(limit, 250))
    url = f"{base_url.rstrip('/')}/products.json"
    products: list[dict] = []
    seen: set[Any] = set()
    for page in range(1, max_pages + 1):
        data = http.json(cache_dir / f"products_page_{page}.json", "GET", url, params={"limit": limit, "page": page})
        batch = data.get("products") if isinstance(data, dict) else None
        if not batch:
            break
        new = [p for p in batch if p.get("id") not in seen]
        if not new:
            break
        seen.update(p.get("id") for p in new)
        products.extend(new)
        if progress:
            progress(f"page {page}: {len(products)} products so far", None)
    else:
        log.warning("%s: stopped at max_pages=%d; the catalogue may be incomplete", url, max_pages)
    return products


def fetch_shopify_browser(base_url: str, *, progress: Progress | None = None) -> list[dict]:
    """The same feed through a visible browser window, for stores that refuse scripts. Needs the optional `playwright` package."""
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError:
        raise CatalogueError("the store refused the request. Install the browser fallback: pip install playwright && playwright install chromium")
    products: list[dict] = []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=False)
            page = browser.new_page()
            for n in range(1, 101):
                page.wait_for_timeout(3000)
                resp = page.goto(f"{base_url.rstrip('/')}/products.json?limit=250&page={n}")
                if not resp or not resp.ok:
                    raise CatalogueError(f"the store refused the browser too (page {n})")
                batch = resp.json().get("products")
                if not batch:
                    break
                products.extend(batch)
                if progress:
                    progress(f"browser page {n}: {len(products)} products so far", None)
            browser.close()
    except Error as exc:
        raise CatalogueError(f"browser fetch failed: {exc}")
    return products


# ---------------------------------------------------------------------------------------------------------------- Bambu Lab store API

BAMBU_API = "https://ap-store-api.bambulab.com"
BAMBU_KEYWORDS = ["filament", "PLA", "PETG", "ABS", "ASA", "TPU", "PC", "PA", "printer", "AMS", "accessory", "spare parts", "Maker's Supply",
                  "laser", "crafting", "CyberBrick"]
BAMBU_HEADERS = {"Bbl-Locale": "en-US", "X-BBL-STORE-REGION": "AU"}


def fetch_bambu_products(http: Http, base_url: str, cache_dir: Path, *, api_base: str = BAMBU_API, keywords: list[str] | None = None,
                         page_size: int = 24, max_pages: int = 100, progress: Progress | None = None) -> dict:
    """Crawl the store: the navigation endpoint, then keyword searches for product slugs, then one detail request per slug.
    Returns {'products': [{'seoCode', 'name', 'discovery_sources', 'detail', 'detail_status'}], 'generated_at_local'}."""
    say = progress or (lambda m, f=None: None)
    products: dict[str, dict] = {}
    page_size = max(1, min(page_size, 50))

    def add(slug: Any, name: str | None, source: str) -> None:
        slug = unquote(str(slug or "")).strip().strip("/")
        if not slug:
            return
        item = products.setdefault(slug, {"seoCode": slug, "name": name, "discovery_sources": []})
        if name and not item.get("name"):
            item["name"] = name
        if source not in item["discovery_sources"]:
            item["discovery_sources"].append(source)

    def walk(obj: Any) -> None:
        if isinstance(obj, dict):
            link, label = obj.get("link") or "", obj.get("label") or obj.get("name")
            if isinstance(link, str) and link.startswith("/products/"):
                add(link.split("/products/", 1)[1].split("?", 1)[0].split("/", 1)[0], label, "navigation")
            if obj.get("seoCode"):
                add(obj["seoCode"], label, "navigation_seoCode")
            for v in obj.values():
                if isinstance(v, (dict, list)):
                    walk(v)
        elif isinstance(obj, list):
            for v in obj:
                walk(v)

    say("reading the store navigation", 0.0)
    nav = http.json(cache_dir / "navigation.json", "GET", f"{api_base}/mall-base/homePage/navigationBar/info")
    if nav.get("code") != 1:
        raise CatalogueError(f"the Bambu store navigation answered code {nav.get('code')}: {nav.get('message')}")
    walk(nav.get("data", []))

    for k, keyword in enumerate(keywords or BAMBU_KEYWORDS):
        say(f"searching '{keyword}' ({len(products)} products so far)", 0.02 + 0.08 * k / max(1, len(keywords or BAMBU_KEYWORDS)))
        for page in range(1, max_pages + 1):
            try:
                data = http.json(cache_dir / "search" / f"{safe_name(keyword)}_page_{page}.json", "POST", f"{api_base}/mall-goods/product/globalSearchV2",
                                 body={"content": keyword, "current": page, "size": page_size})
            except CatalogueError as exc:
                log.warning("search '%s' page %d failed: %s", keyword, page, exc)
                break
            records = (((data or {}).get("data") or {}).get("page") or {}).get("records")
            records = records if isinstance(records, list) else []
            for rec in records:
                if not isinstance(rec, dict):
                    continue
                slug = rec.get("seoCode") or rec.get("handle")
                if not slug:
                    m = re.search(r"/products/([^/?#]+)", rec.get("link") or rec.get("url") or "")
                    slug = m.group(1) if m else None
                add(slug, rec.get("name") or rec.get("title") or rec.get("productName"), f"search:{keyword}")
            if len(records) < page_size:
                break

    total = len(products)
    for i, (slug, item) in enumerate(sorted(products.items()), 1):
        try:
            det = http.json(cache_dir / "details" / f"{safe_name(slug)}.json", "GET", f"{api_base}/mall-goods/product/queryById", params={"seoCode": slug})
            if det.get("code") == 1 and isinstance(det.get("data"), dict):
                item["detail"], item["detail_status"] = det["data"], "ok"
                item["name"] = det["data"].get("name") or det["data"].get("productName") or item.get("name")
            else:
                item["detail_status"] = "api_error"
        except CatalogueCancelled:
            raise
        except CatalogueError as exc:
            item["detail_status"], item["detail_error"] = "fetch_error", str(exc)
        if i % 10 == 0 or i == total:
            say(f"product details {i}/{total}", 0.1 + 0.9 * i / total)
    return {"generated_at_local": time.strftime("%Y-%m-%d %H:%M:%S"), "region": "AU",
            "products": sorted(products.values(), key=lambda x: (x.get("name") or x["seoCode"]).lower())}
