"""Polite web fetching: identifies itself, obeys robots.txt, waits between
requests, and turns HTML into plain text for the AI. Used for Ocean Air's own
sites now and for prospect websites in Phase 3."""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
import urllib.robotparser
from html.parser import HTMLParser
from typing import Callable
from urllib.parse import urlparse

USER_AGENT = "OceanAirB2B-Research/1.0 (+https://oceanairtravels.com)"
_SKIP_TAGS = {"script", "style", "noscript", "svg", "iframe", "template"}
_BLOCK_TAGS = {"p", "div", "li", "br", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section",
               "article", "header", "footer", "ul", "ol", "table"}


class FetchError(RuntimeError):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status  # HTTP status when the server answered, else None


# Platforms whose terms forbid scraping. Never fetched, whatever robots.txt says.
NEVER_FETCH = {"linkedin.com", "instagram.com", "facebook.com", "fb.com", "tiktok.com", "x.com",
               "twitter.com", "threads.net", "google.com", "maps.google.com"}


def links(html: str, base_url: str) -> list[tuple[str, str]]:
    """(absolute href, link text) pairs from a page."""
    from urllib.parse import urljoin
    out = []
    for m in re.finditer(r"<a\b[^>]*href=[\"']([^\"'#]+)[\"'][^>]*>(.*?)</a>", html, re.S | re.I):
        text = re.sub(r"<[^>]+>", " ", m.group(2))
        out.append((urljoin(base_url, m.group(1).strip()), " ".join(text.split())[:80]))
    return out


def html_lang(html: str) -> str | None:
    m = re.search(r"<html[^>]*\blang=[\"']([a-zA-Z-]+)[\"']", html, re.I)
    return m.group(1) if m else None


Fetcher = Callable[[str], str]


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.json_ld: list[str] = []
        self._skip = 0
        self._in_ld = False

    def handle_starttag(self, tag, attrs):
        if tag == "script" and dict(attrs).get("type") == "application/ld+json":
            self._in_ld = True
        if tag in _SKIP_TAGS:
            self._skip += 1
        if tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in _SKIP_TAGS and self._skip:
            self._skip -= 1
        if tag == "script":
            self._in_ld = False
        if tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data):
        if self._in_ld:
            self.json_ld.append(data)
        elif not self._skip:
            self.parts.append(data)


def html_to_text(html: str) -> tuple[str, list[dict]]:
    """Visible text of a page, plus any schema.org JSON-LD blocks."""
    p = _TextExtractor()
    p.feed(html)
    text = re.sub(r"[ \t\r\f\v]+", " ", "".join(p.parts))
    text = re.sub(r"\n\s*\n+", "\n", text).strip()
    blocks = []
    for raw in p.json_ld:
        try:
            blocks.append(json.loads(raw))
        except ValueError:
            pass
    return text, blocks


class PoliteFetcher:
    def __init__(self, delay_seconds: float = 1.5, timeout: int = 30) -> None:
        self.delay = delay_seconds
        self.timeout = timeout
        self._robots: dict[str, urllib.robotparser.RobotFileParser] = {}
        self._last = 0.0

    def allowed(self, url: str) -> bool:
        parts = urlparse(url)
        root = f"{parts.scheme}://{parts.netloc}"
        if root not in self._robots:
            rp = urllib.robotparser.RobotFileParser()
            try:
                rp.parse(self._get(root + "/robots.txt").splitlines())
            except FetchError as e:
                if e.status is not None and 400 <= e.status < 500:
                    rp.parse([])  # no robots.txt (404, 403 ...): everything allowed (RFC 9309)
                else:
                    # Server error, timeout or no answer: robots.txt is unreachable, so the
                    # whole site is treated as disallowed for now (RFC 9309, section 2.3.1.4).
                    rp.parse(["User-agent: *", "Disallow: /"])
            self._robots[root] = rp
        return self._robots[root].can_fetch(USER_AGENT, url)

    def _get(self, url: str) -> str:
        wait = self.delay - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                                   "Accept-Language": "en"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                charset = resp.headers.get_content_charset() or "utf-8"
                return resp.read(5_000_000).decode(charset, errors="replace")
        except urllib.error.HTTPError as e:
            raise FetchError(f"{url}: {e}", status=e.code) from None
        except (urllib.error.URLError, TimeoutError) as e:
            raise FetchError(f"{url}: {e}") from None
        finally:
            self._last = time.monotonic()

    def __call__(self, url: str) -> str:
        if not url.startswith("https://"):
            raise FetchError(f"Only https URLs are fetched: {url}")
        host = (urlparse(url).hostname or "").lower()
        if any(host == d or host.endswith("." + d) for d in NEVER_FETCH):
            raise FetchError(f"{host} is a platform whose terms forbid automated access; "
                             "it is never fetched. Social links are recorded, not scraped.")
        if not self.allowed(url):
            raise FetchError(f"robots.txt does not allow fetching {url} (or the site's robots.txt could "
                             "not be read; try again later or check the site yourself)")
        return self._get(url)


def sitemap_urls(xml: str) -> list[str]:
    return [u.strip() for u in re.findall(r"<loc>\s*([^<]+?)\s*</loc>", xml)]
