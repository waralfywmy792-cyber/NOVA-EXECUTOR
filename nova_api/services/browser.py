"""Read-only browser agent: fetch one approved public page and extract it.

Fetching goes through the safe integration layer (HTTPS only, allowlisted
hosts, SSRF checks, no redirects, timeout and size caps). Extraction is a
pure HTML parse: title, visible text, headings, metadata (description,
author, OpenGraph/Twitter cards, canonical URL, language), images and
deduplicated links classified internal/external. Scripts are never run,
forms are counted but never submitted, and nothing is clicked or posted.
Non-HTML responses (plain text, JSON) are returned as bounded text with
the same result shape and empty page structure.
"""
from __future__ import annotations

import math
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

from nova_api.config import settings
from nova_api.services.integrations import IntegrationError, SafeHttpClient

_SKIP_TAGS = {"script", "style", "noscript", "svg", "iframe", "template"}
_BLOCK_TAGS = {"p", "div", "section", "article", "li", "br", "tr",
               "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "pre"}
_HEADING_TAGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}
_MAX_HEADINGS = 100
_MAX_IMAGES = 50
_MAX_META_ENTRIES = 40
_WORDS_PER_MINUTE = 200


class BrowserError(ValueError):
    pass


def _clean(parts, limit: int) -> str:
    return " ".join("".join(parts).split())[:limit]


class _Extractor(HTMLParser):
    def __init__(self, base_url: str, max_links: int):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.page_host = (urlparse(base_url).hostname or "").lower()
        self.max_links = max_links
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []
        self.links: list[dict] = []
        self.headings: list[dict] = []
        self.images: list[dict] = []
        self.meta: dict[str, str] = {}
        self.open_graph: dict[str, str] = {}
        self.twitter: dict[str, str] = {}
        self.canonical_url = ""
        self.language = ""
        self.charset = ""
        self.forms = 0
        self.tables = 0
        self.links_seen = 0
        self._seen_link_urls: set[str] = set()
        self._seen_image_urls: set[str] = set()
        self._skip_depth = 0
        self._in_title = False
        self._link_href: str | None = None
        self._link_rel = ""
        self._link_text: list[str] = []
        self._heading_level: int | None = None
        self._heading_text: list[str] = []

    # -- helpers ---------------------------------------------------------
    def _resolve(self, href: str) -> str:
        return urljoin(self.base_url, href)

    def _flush_link(self):
        if not self._link_href:
            return
        url, self._link_href = self._link_href, None
        text = _clean(self._link_text, 200)
        self._link_text = []
        self.links_seen += 1
        if url in self._seen_link_urls:
            return  # duplicates keep the first anchor text seen
        self._seen_link_urls.add(url)
        if len(self.links) < self.max_links:
            host = (urlparse(url).hostname or "").lower()
            self.links.append({
                "url": url,
                "text": text,
                "rel": self._link_rel,
                "internal": host == self.page_host,
            })
        self._link_rel = ""

    def _flush_heading(self):
        if self._heading_level is None:
            return
        text = _clean(self._heading_text, 300)
        if text and len(self.headings) < _MAX_HEADINGS:
            self.headings.append({"level": self._heading_level, "text": text})
        self._heading_level = None
        self._heading_text = []

    def _handle_meta(self, attrs: dict):
        content = (attrs.get("content") or "").strip()[:500]
        if attrs.get("charset"):
            self.charset = attrs["charset"].strip().lower()[:40]
        key = (attrs.get("name") or attrs.get("property")
               or attrs.get("http-equiv") or "").strip().lower()
        if not key or not content:
            return
        if key.startswith("og:") and len(self.open_graph) < _MAX_META_ENTRIES:
            self.open_graph.setdefault(key[3:], content)
        elif key.startswith("twitter:") and len(self.twitter) < _MAX_META_ENTRIES:
            self.twitter.setdefault(key[8:], content)
        elif len(self.meta) < _MAX_META_ENTRIES:
            self.meta.setdefault(key, content)

    def _handle_image(self, attrs: dict):
        src = (attrs.get("src") or "").strip()
        if not src or src.startswith(("data:", "blob:", "javascript:")):
            return
        url = self._resolve(src)
        if url in self._seen_image_urls or len(self.images) >= _MAX_IMAGES:
            return
        self._seen_image_urls.add(url)
        self.images.append({
            "url": url,
            "alt": " ".join((attrs.get("alt") or "").split())[:200],
        })

    # -- parser hooks ----------------------------------------------------
    def handle_starttag(self, tag, attrs_list):
        attrs = dict(attrs_list)
        if tag in _SKIP_TAGS:
            self._skip_depth += 1
            return
        if tag == "html" and attrs.get("lang"):
            self.language = attrs["lang"].strip().lower()[:20]
        elif tag == "base" and attrs.get("href"):
            # A <base> in <head> rebases every relative URL after it.
            self.base_url = urljoin(self.base_url, attrs["href"].strip())
        elif tag == "meta":
            self._handle_meta(attrs)
        elif tag == "link" and "canonical" in (attrs.get("rel") or "").lower():
            if attrs.get("href"):
                self.canonical_url = self._resolve(attrs["href"].strip())[:2048]
        elif tag == "title":
            self._in_title = True
        elif tag == "img" and self._skip_depth == 0:
            self._handle_image(attrs)
        elif tag == "form":
            self.forms += 1
        elif tag == "table":
            self.tables += 1
        elif tag == "a" and self._skip_depth == 0:
            self._flush_link()  # tolerate a previous unclosed anchor
            href = (attrs.get("href") or "").strip()
            if href and not href.lower().startswith(
                    ("#", "javascript:", "mailto:", "tel:", "data:")):
                self._link_href = self._resolve(href)
                self._link_rel = " ".join(
                    (attrs.get("rel") or "").lower().split())[:100]
                self._link_text = []
        if tag in _HEADING_TAGS and self._skip_depth == 0:
            self._flush_heading()
            self._heading_level = _HEADING_TAGS[tag]
            self._heading_text = []
        if tag in _BLOCK_TAGS:
            self.text_parts.append("\n")

    def handle_startendtag(self, tag, attrs):
        # Void elements written as <meta .../> or <img .../>.
        if tag in {"meta", "img", "link", "base", "br"}:
            self.handle_starttag(tag, attrs)
        else:
            super().handle_startendtag(tag, attrs)

    def handle_endtag(self, tag):
        if tag in _SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if tag == "title":
            self._in_title = False
        elif tag == "a":
            self._flush_link()
        if tag in _HEADING_TAGS:
            self._flush_heading()
        if tag in _BLOCK_TAGS:
            self.text_parts.append("\n")

    def handle_data(self, data):
        if self._skip_depth:
            return
        if self._in_title:
            self.title_parts.append(data)
            return
        if data.strip():
            self.text_parts.append(data)
            if self._link_href:
                self._link_text.append(data)
            if self._heading_level is not None:
                self._heading_text.append(data)

    def close(self):
        super().close()
        self._flush_link()     # unclosed <a> at end of document
        self._flush_heading()  # unclosed heading likewise


def _empty_structure() -> dict:
    return {
        "headings": [], "description": "", "author": "", "keywords": [],
        "robots": "", "canonical_url": "", "language": "", "charset": "",
        "meta": {}, "open_graph": {}, "twitter": {}, "images": [],
        "forms": 0, "tables": 0, "links_seen": 0, "links_truncated": False,
    }


def extract_page(html: str, base_url: str, max_text: int | None = None,
                 max_links: int | None = None) -> dict:
    """Extract title, text, structure and links from an HTML document."""
    parser = _Extractor(base_url, max_links or settings.browser_max_links)
    parser.feed((html or "")[: settings.integration_max_response_bytes])
    parser.close()
    lines = [" ".join(line.split())
             for line in "".join(parser.text_parts).splitlines()]
    text = "\n".join(line for line in lines if line)
    limit = max_text or settings.browser_max_text_chars
    words = len(text.split())
    keywords = [word.strip() for word in
                parser.meta.get("keywords", "").split(",") if word.strip()]
    return {
        "title": _clean(parser.title_parts, 300)
                 or parser.open_graph.get("title", "")[:300],
        "text": text[:limit],
        "text_truncated": len(text) > limit,
        "links": parser.links,
        "headings": parser.headings,
        "description": parser.meta.get("description", "")
                       or parser.open_graph.get("description", ""),
        "author": parser.meta.get("author", ""),
        "keywords": keywords[:30],
        "robots": parser.meta.get("robots", ""),
        "canonical_url": parser.canonical_url,
        "language": parser.language,
        "charset": parser.charset,
        "meta": parser.meta,
        "open_graph": parser.open_graph,
        "twitter": parser.twitter,
        "images": parser.images,
        "forms": parser.forms,
        "tables": parser.tables,
        "links_seen": parser.links_seen,
        "links_truncated": len(parser._seen_link_urls) > len(parser.links),
        "word_count": words,
        "reading_time_minutes": round(words / _WORDS_PER_MINUTE, 2),
    }


def _plain_page(text: str, limit: int) -> dict:
    words = len(text.split())
    return {
        "title": "",
        "text": text[:limit],
        "text_truncated": len(text) > limit,
        "links": [],
        **_empty_structure(),
        "word_count": words,
        "reading_time_minutes": round(words / _WORDS_PER_MINUTE, 2),
    }


def fetch_page(url: str, client: SafeHttpClient | None = None) -> dict:
    """Fetch and extract one page. Caller must already hold human approval."""
    url = (url or "").strip()
    if not url or len(url) > 2048:
        raise BrowserError("a valid url is required")
    if any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in url):
        raise BrowserError("URL contains whitespace or control characters")
    if urlparse(url).scheme.lower() != "https":
        raise BrowserError("only https URLs are allowed")
    try:
        result = (client or SafeHttpClient()).get(url)
    except IntegrationError as exc:
        raise BrowserError(str(exc)) from exc
    if result["status"] >= 400:
        raise BrowserError(f"page returned HTTP {result['status']}")
    content_type = (result.get("content_type") or "").lower()
    is_html = ("html" in content_type or "xhtml" in content_type
               or not content_type)
    if is_html:
        page = extract_page(result["text"], url)
    else:
        page = _plain_page(result["text"], settings.browser_max_text_chars)
    return {
        "url": url,
        "status": result["status"],
        "content_type": result["content_type"],
        "bytes": result["bytes"],
        "is_html": is_html,
        **page,
    }


def page_outline(page: dict) -> list[str]:
    """Indented heading outline for quick display in reports and the UI."""
    return ["  " * (heading["level"] - 1) + heading["text"]
            for heading in page.get("headings", [])]


def summarise_page(page: dict) -> dict:
    """Counts-only summary; safe to log or audit without page content."""
    links = page.get("links", [])
    return {
        "title_chars": len(page.get("title", "")),
        "word_count": page.get("word_count", 0),
        "headings": len(page.get("headings", [])),
        "links": len(links),
        "internal_links": sum(1 for link in links if link.get("internal")),
        "external_links": sum(1 for link in links if not link.get("internal")),
        "images": len(page.get("images", [])),
        "forms": page.get("forms", 0),
        "tables": page.get("tables", 0),
        "text_truncated": bool(page.get("text_truncated")),
        "reading_time_minutes": page.get(
            "reading_time_minutes",
            math.ceil(page.get("word_count", 0) / _WORDS_PER_MINUTE)),
    }
