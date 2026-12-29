"""The catalogue cache, search, and the background refresh (DECISIONS D73).

Each source is kept as one JSON file in the data folder (`catalogue/<source>.typed.json`) plus the raw store responses (`catalogue/raw/<source>/`).
A copy younger than `ttl_hours` (24) is used as it is. Searching never makes a request: it reads the copy on disk, and says when there is none.
Refreshing is a background thread, because the first Bambu crawl is about 800 polite requests (several minutes).
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable

import httpx

from app.core import notify
from app.core.config import AppConfig, CatalogueSourceConfig
from app.core.exceptions import NotFoundError
from app.services.catalogue import fetch, parse
from app.services.catalogue.types import SCHEMA_VERSION, Product, TypedCatalogue, typed_from_dict

log = logging.getLogger("forge.catalogue")

KINDS_FOR = {"filament": ("filament",), "part": ("part", "other", "consumable"), "consumable": ("consumable", "part", "other")}


class CatalogueStore:
    def __init__(self, cfg: AppConfig, transport: httpx.BaseTransport | None = None, sleep: Callable[[float], None] = time.sleep):
        self.cfg, self.transport, self.sleep = cfg, transport, sleep
        self.root = cfg.data_dir / "catalogue"
        self._memo: dict[str, tuple[float, TypedCatalogue, float]] = {}

    # ------------------------------------------------------------------ sources and files
    def sources(self) -> list[CatalogueSourceConfig]:
        return [s for s in self.cfg.catalogue.sources if s.enabled]

    def source(self, name: str) -> CatalogueSourceConfig:
        for s in self.sources():
            if s.name == name:
                return s
        raise NotFoundError(f"unknown catalogue source '{name}'")

    def typed_path(self, name: str) -> Path:
        return self.root / f"{name}.typed.json"

    def load(self, name: str) -> tuple[TypedCatalogue, float] | None:
        """(catalogue, fetched_at) from disk, or None when there is no usable copy (missing, unreadable, or written by an older schema)."""
        path = self.typed_path(name)
        try:
            mtime = path.stat().st_mtime
        except OSError:
            return None
        memo = self._memo.get(name)
        if memo and memo[0] == mtime:
            return memo[1], memo[2]
        try:
            blob = json.loads(path.read_text(encoding="utf-8"))
            if blob.get("schema_version") != SCHEMA_VERSION:
                return None
            cat = typed_from_dict(blob["catalogue"])
            fetched = float(blob.get("fetched_at", mtime))
        except (OSError, ValueError, KeyError, TypeError):
            return None
        self._memo[name] = (mtime, cat, fetched)
        return cat, fetched

    # ------------------------------------------------------------------ refresh (blocking; the manager runs it in a thread)
    def refresh(self, name: str, *, force: bool = False, progress: fetch.Progress | None = None, cancelled: Callable[[], bool] | None = None) -> TypedCatalogue:
        sc, cc = self.source(name), self.cfg.catalogue
        headers = fetch.BAMBU_HEADERS if sc.kind == "bambu" else None
        raw_dir = self.root / "raw" / sc.name
        label = sc.label or sc.name
        with fetch.make_client(self.transport, headers=headers) as client:
            http = fetch.Http(client, delay=cc.request_delay, max_age_s=cc.ttl_hours * 3600, refresh=force, sleep=self.sleep, cancelled=cancelled)
            if sc.kind == "bambu":
                raw = fetch.fetch_bambu_products(http, sc.base_url, raw_dir, api_base=sc.api_base or fetch.BAMBU_API, progress=progress)
                cat = parse.build_bambu_catalogue(raw, source=sc.name, label=label, base_url=sc.base_url, currency=sc.currency.upper(), region=sc.region)
            else:
                try:
                    products = fetch.fetch_shopify_products(http, sc.base_url, raw_dir, progress=progress)
                except fetch.CatalogueCancelled:
                    raise
                except fetch.CatalogueError:
                    if self.transport:   # tests use a fake transport: never open a browser there
                        raise
                    products = fetch.fetch_shopify_browser(sc.base_url, progress=progress)
                cat = parse.build_shopify_catalogue(products, source=sc.name, label=label, base_url=sc.base_url, currency=sc.currency.upper(),
                                                    region=sc.region, default_diameter_mm=sc.default_diameter_mm)
        now = time.time()
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.typed_path(name)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"schema_version": SCHEMA_VERSION, "fetched_at": now, "catalogue": cat.to_dict()}, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
        self._memo.pop(name, None)
        return cat

    # ------------------------------------------------------------------ status, search, item
    def status(self) -> list[dict[str, Any]]:
        rows = []
        ttl = self.cfg.catalogue.ttl_hours * 3600
        for sc in self.sources():
            loaded = self.load(sc.name)
            row: dict[str, Any] = {"name": sc.name, "label": sc.label or sc.name, "kind": sc.kind, "base_url": sc.base_url, "colour_from": sc.colour_from,
                                   "loaded": loaded is not None, "age_hours": None, "fresh": False, "filaments": 0, "parts": 0, "consumables": 0, "other": 0}
            if loaded:
                cat, at = loaded
                row.update(age_hours=round((time.time() - at) / 3600, 2), fresh=(time.time() - at) < ttl, filaments=len(cat.filaments), parts=len(cat.parts),
                           consumables=len(cat.consumables), other=len(cat.other))
            rows.append(row)
        return rows

    @staticmethod
    def _haystack(p: Product) -> str:
        bits = [p.name, p.vendor or "", p.product_type or "", *p.categories, getattr(p, "material", None) or "", getattr(p, "subtype", None) or "",
                getattr(p, "part_type", None) or "", getattr(p, "consumable_type", None) or "", *(getattr(p, "compatible_models", None) or []),
                *[c.name for c in (getattr(p, "colours", None) or [])]]
        return " ".join(bits).lower()

    def summary(self, p: Product, cat: TypedCatalogue) -> dict[str, Any]:
        d: dict[str, Any] = {"source": p.source, "source_label": cat.label, "slug": p.slug, "name": p.name, "kind": p.kind, "url": p.url, "image_url": p.image_url,
                             "price_min": p.price_min, "price_max": p.price_max, "currency": cat.currency, "in_stock": p.in_stock, "variants": len(p.variants),
                             "vendor": p.vendor}
        for k in ("material", "subtype", "part_type", "consumable_type", "compatible_models"):
            if hasattr(p, k):
                d[k] = getattr(p, k)
        if hasattr(p, "colours"):
            d["colours"] = len(p.colours)
        return d

    def search(self, kind: str, q: str, limit: int = 20, sources: list[str] | None = None) -> dict[str, Any]:
        """Search the cached catalogues for a filament, part or consumable. No requests are made."""
        kinds = KINDS_FOR.get(kind)
        if kinds is None:
            raise NotFoundError("kind must be filament, part or consumable")
        tokens = re.findall(r"[a-z0-9+.]+", q.lower())
        results: list[tuple[int, str, dict]] = []
        missing: list[str] = []
        for sc in self.sources():
            if sources and sc.name not in sources:
                continue
            loaded = self.load(sc.name)
            if loaded is None:
                missing.append(sc.label or sc.name)
                continue
            cat = loaded[0]
            for p in cat.all_products():
                if p.kind not in kinds:
                    continue
                hay = self._haystack(p)
                if tokens and not all(t in hay for t in tokens):
                    continue
                name = p.name.lower()
                score = sum(3 for t in tokens if t in name) + sum(1 for t in tokens if re.search(rf"\b{re.escape(t)}", name))
                score += 5 if tokens and name.startswith(" ".join(tokens)) else 0
                score += 2 if p.kind == kinds[0] else 0          # the exact kind first, near kinds after
                results.append((-score, name, self.summary(p, cat)))
        results.sort(key=lambda t: (t[0], t[1]))
        return {"items": [r[2] for r in results[:limit]], "total": len(results), "not_loaded": missing}

    def find(self, source: str, slug: str) -> tuple[Product, TypedCatalogue]:
        self.source(source)
        loaded = self.load(source)
        if loaded is None:
            raise NotFoundError(f"the {source} catalogue has not been loaded yet")
        for p in loaded[0].all_products():
            if p.slug == slug:
                return p, loaded[0]
        raise NotFoundError("that catalogue item was not found (the catalogue may have been refreshed since)")

    def item(self, source: str, slug: str) -> dict[str, Any]:
        p, cat = self.find(source, slug)
        d = asdict(p)
        d["description"] = (d.get("description") or "")[:600] or None
        d["source_label"], d["currency"], d["colour_from"] = cat.label, cat.currency, self.source(source).colour_from
        return d


class CatalogueManager:
    """Runs refreshes in one background thread and reports progress. Only one refresh runs at a time."""

    def __init__(self, store: CatalogueStore):
        self.store = store
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._cancel = threading.Event()
        self._run: dict[str, Any] = {"running": False, "source": None, "message": "", "fraction": None, "error": None, "finished_at": None, "errors": {}}

    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def status(self) -> dict[str, Any]:
        with self._lock:
            run = dict(self._run)
        return {"enabled": self.store.cfg.catalogue.enabled, "ttl_hours": self.store.cfg.catalogue.ttl_hours, "sources": self.store.status(), "refresh": run}

    def refresh(self, source: str | None = None, force: bool = False) -> dict[str, Any]:
        if not self.store.cfg.catalogue.enabled:
            raise fetch.CatalogueError("store catalogues are switched off (catalogue.enabled in config.yaml)")
        names = [source] if source else [s.name for s in self.store.sources()]
        for n in names:
            self.store.source(n)                      # unknown name: 404 now, not later in the thread
        with self._lock:
            if self.running():
                raise fetch.CatalogueError("a catalogue refresh is already running")
            self._cancel.clear()
            self._run = {"running": True, "source": names[0], "message": "starting", "fraction": 0.0, "error": None, "finished_at": None, "errors": {}}
            self._thread = threading.Thread(target=self._work, args=(names, force), name="catalogue-refresh", daemon=True)
            self._thread.start()
        return self.status()

    def _set(self, **kw: Any) -> None:
        with self._lock:
            self._run.update(kw)

    @notify.announces
    def _work(self, names: list[str], force: bool) -> None:
        errors: dict[str, str] = {}
        for n in names:
            self._set(source=n, message="starting", fraction=0.0)
            try:
                self.store.refresh(n, force=force, progress=lambda m, f=None, n=n: self._set(message=m, fraction=f), cancelled=self._cancel.is_set)
            except fetch.CatalogueCancelled:
                errors[n] = "cancelled"
                break
            except Exception as exc:       # one store being down must not stop the others
                log.warning("catalogue refresh of %s failed: %s", n, exc)
                errors[n] = f"{type(exc).__name__}: {str(exc)[:300]}"
        self._set(running=False, message="done" if not errors else "finished with errors", fraction=1.0, finished_at=time.strftime("%Y-%m-%d %H:%M:%S"),
                  error="; ".join(f"{k}: {v}" for k, v in errors.items()) or None, errors=errors)

    def maybe_auto_refresh(self) -> None:
        """If auto_refresh is on and any loaded copy is older than the TTL (or a source has none), start a refresh. Never blocks."""
        cc = self.store.cfg.catalogue
        if not (cc.enabled and cc.auto_refresh) or self.running():
            return
        if any(not r["fresh"] for r in self.store.status()):
            try:
                self.refresh()
            except fetch.CatalogueError:
                pass

    def wait(self, timeout: float = 10.0) -> None:
        t = self._thread
        if t:
            t.join(timeout)

    def shutdown(self) -> None:
        self._cancel.set()
        self.wait(5)
