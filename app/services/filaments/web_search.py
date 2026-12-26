"""Web search and page text for the spool scan (DECISIONS D56).

Nothing here is trusted: search results and pages are untrusted text. They are never executed or obeyed, only read, and any value the spool scan
takes from a page has to be quoted from that page (see `spool_scan`). Only public http(s) addresses are fetched: a name that resolves to a
private, loopback or link-local address is refused, including after a redirect. (A name that changes its answer between the check and the
fetch, "DNS rebinding", is not defended against; Forge only fetches while the owner scans a spool.)
Not run against the real internet from the build sandbox: the DuckDuckGo page layout and the fetch rules are written from knowledge.
"""
from __future__ import annotations

import ipaddress
import logging
import re
import socket
from dataclasses import dataclass
from html import unescape
from html.parser import HTMLParser
from typing import Any, Callable
from urllib.parse import parse_qs, quote_plus, unquote, urljoin, urlparse

import httpx

from app.core.config import WebSearchConfig
from app.core.exceptions import ForgeError

log = logging.getLogger("forge.websearch")
USER_AGENT = "Forge/0.26 (local 3D-print production tool; reading a filament product page)"


class WebSearchError(ForgeError):
    code = "web_search_error"


@dataclass
class SearchResult:
    title: str
    url: str
    snippet: str = ""


def _default_resolver(host: str) -> list[str]:
    return sorted({ai[4][0] for ai in socket.getaddrinfo(host, None)})


def is_public_url(url: str, resolver: Callable[[str], list[str]] = _default_resolver) -> tuple[bool, str]:
    """(allowed, reason). http/https only, no credentials in the address, and every address the name resolves to must be public."""
    try:
        u = urlparse(url)
    except ValueError:
        return False, "not a valid address"
    if u.scheme not in ("http", "https") or not u.hostname:
        return False, "only http and https addresses are read"
    if u.username or u.password:
        return False, "addresses with a login in them are not read"
    host = u.hostname
    try:
        ips = [host] if re.fullmatch(r"[0-9a-fA-F:.]+", host) and (":" in host or host.replace(".", "").isdigit()) else resolver(host)
    except OSError:
        return False, "the name did not resolve"
    if not ips:
        return False, "the name did not resolve"
    for ip in ips:
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            return False, "unreadable address"
        if a.is_private or a.is_loopback or a.is_link_local or a.is_reserved or a.is_multicast or a.is_unspecified:
            return False, f"{host} is on a private or local address, so it is not fetched"
    return True, ""


class _DDGParser(HTMLParser):
    """Pulls results out of DuckDuckGo's HTML page: `a.result__a` (title + link) and `.result__snippet`."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: list[SearchResult] = []
        self._mode: str | None = None
        self._buf: list[str] = []
        self._href = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = dict(attrs)
        cls = (a.get("class") or "").split()
        if tag == "a" and "result__a" in cls:
            self._mode, self._buf, self._href = "title", [], a.get("href") or ""
        elif "result__snippet" in cls and tag in ("a", "div", "td", "span"):
            self._mode, self._buf = "snippet", []

    def handle_data(self, data: str) -> None:
        if self._mode:
            self._buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if self._mode == "title" and tag == "a":
            self.results.append(SearchResult(title=" ".join("".join(self._buf).split()), url=_ddg_target(self._href)))
            self._mode = None
        elif self._mode == "snippet" and tag in ("a", "div", "td", "span"):
            if self.results:
                self.results[-1].snippet = " ".join("".join(self._buf).split())
            self._mode = None


def _ddg_target(href: str) -> str:
    """DuckDuckGo wraps links as //duckduckgo.com/l/?uddg=<encoded target>."""
    h = unescape(href)
    if h.startswith("//"):
        h = "https:" + h
    q = parse_qs(urlparse(h).query)
    if "uddg" in q:
        return unquote(q["uddg"][0])
    return h


class _Text(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "head", "template"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in self.SKIP:
            self._skip += 1
        elif tag in ("br", "p", "div", "li", "tr", "h1", "h2", "h3", "h4", "td", "th"):
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP and self._skip:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def html_to_text(html: str, max_chars: int) -> str:
    p = _Text()
    try:
        p.feed(html)
    except Exception:                       # broken markup: keep what was read
        pass
    text = re.sub(r"[ \t\r\f\v]+", " ", "".join(p.parts))
    text = re.sub(r"\n\s*\n+", "\n", text).strip()
    return text[:max_chars]


class WebSearch:
    def __init__(self, cfg: WebSearchConfig, transport: httpx.BaseTransport | None = None,
                 resolver: Callable[[str], list[str]] = _default_resolver):
        self.cfg, self._transport, self._resolver = cfg, transport, resolver

    def _client(self) -> httpx.Client:
        return httpx.Client(timeout=self.cfg.timeout, transport=self._transport, headers={"User-Agent": USER_AGENT}, follow_redirects=False)

    def search(self, query: str) -> list[SearchResult]:
        if not self.cfg.enabled:
            raise WebSearchError("web search is switched off (spool_scan.web_search.enabled)")
        q = " ".join(query.split())[:200]
        try:
            with self._client() as c:
                if self.cfg.provider == "searxng":
                    if not self.cfg.searxng_url:
                        raise WebSearchError("provider searxng needs spool_scan.web_search.searxng_url")
                    r = c.get(self.cfg.searxng_url.rstrip("/") + "/search", params={"q": q, "format": "json"})
                    r.raise_for_status()
                    out = [SearchResult(x.get("title") or "", x.get("url") or "", x.get("content") or "") for x in (r.json().get("results") or [])]
                else:
                    r = c.get("https://html.duckduckgo.com/html/", params={"q": q})
                    r.raise_for_status()
                    p = _DDGParser()
                    p.feed(r.text)
                    out = p.results
        except httpx.HTTPError as exc:
            raise WebSearchError(f"web search failed: {exc}") from exc
        except ValueError as exc:
            raise WebSearchError(f"web search answered something unreadable: {exc}") from exc
        seen: set[str] = set()
        keep = []
        for x in out:
            if x.url and x.url not in seen and x.url.startswith(("http://", "https://")):
                seen.add(x.url)
                keep.append(x)
        return keep[: self.cfg.max_results]

    def fetch_text(self, url: str) -> str:
        """The readable text of a public page (up to `page_max_chars`). Redirects are followed by hand, at most 3, each checked."""
        cur = url
        with self._client() as c:
            for _hop in range(4):
                ok, why = is_public_url(cur, self._resolver)
                if not ok:
                    raise WebSearchError(why)
                try:
                    with c.stream("GET", cur) as r:
                        if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                            cur = urljoin(cur, r.headers["location"])
                            continue
                        r.raise_for_status()
                        ctype = r.headers.get("content-type", "").lower()
                        if "html" not in ctype and "text" not in ctype:
                            raise WebSearchError(f"not a text page ({ctype or 'unknown type'})")
                        body = b""
                        for chunk in r.iter_bytes():
                            body += chunk
                            if len(body) > self.cfg.page_max_bytes:
                                break
                        enc = r.encoding or "utf-8"
                except httpx.HTTPError as exc:
                    raise WebSearchError(f"could not read {url}: {exc}") from exc
                return html_to_text(body.decode(enc, errors="replace"), self.cfg.page_max_chars)
        raise WebSearchError("too many redirects")
