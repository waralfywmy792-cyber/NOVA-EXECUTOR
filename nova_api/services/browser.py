"""Read-only browser agent: fetch one approved public page and extract it.

Fetching goes through the safe integration layer (HTTPS only, allowlisted
hosts, SSRF checks, no redirects, timeout and size caps). Extraction is a
pure HTML parse: title, visible text and links. Scripts are never run,
forms are never submitted, and nothing is clicked or posted.
"""
from __future__ import annotations

from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

from nova_api.config import settings
from nova_api.services.integrations import IntegrationError, SafeHttpClient

_SKIP_TAGS = {"script", "style", "noscript", "svg", "iframe", "template"}


class BrowserError(ValueError):
    pass


class _Extractor(HTMLParser):
    def __init__(self, base_url: str, max_links: int):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.max_links = max_links
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []
        self.links: list[dict] = []
        self._skip_depth = 0
        self._in_title = False
        self._link_href: str | None = None
        self._link_text: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP_TAGS:
            self._skip_depth += 1
            return
        if tag == "title":
            self._in_title = True
        elif tag == "a" and self._skip_depth == 0:
            href = dict(attrs).get("href", "").strip()
            if href and not href.startswith(("#", "javascript:", "mailto:", "tel:")):
                self._link_href = urljoin(self.base_url, href)
                self._link_text = []
        elif tag in {"p", "div", "section", "article", "li", "br", "h1", "h2", "h3", "h4"}:
            self.text_parts.append("\n")

    def handle_endtag(self, tag):
        if tag in _SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if tag == "title":
            self._in_title = False
        elif tag == "a" and self._link_href:
            if len(self.links) < self.max_links:
                text = " ".join("".join(self._link_text).split())[:200]
                self.links.append({"url": self._link_href, "text": text})
            self._link_href = None
            self._link_text = []

    def handle_data(self, data):
        if self._skip_depth:
            return
        if self._in_title:
            self.title_parts.append(data)
        elif data.strip():
            self.text_parts.append(data)
            if self._link_href:
                self._link_text.append(data)


def extract_page(html: str, base_url: str, max_text: int | None = None,
                 max_links: int | None = None) -> dict:
    """Extract title, visible text and links from an HTML document."""
    parser = _Extractor(base_url, max_links or settings.browser_max_links)
    parser.feed(html[: settings.integration_max_response_bytes])
    parser.close()
    lines = [" ".join(line.split()) for line in "".join(parser.text_parts).splitlines()]
    text = "\n".join(line for line in lines if line)
    limit = max_text or settings.browser_max_text_chars
    return {
        "title": " ".join("".join(parser.title_parts).split())[:300],
        "text": text[:limit],
        "text_truncated": len(text) > limit,
        "links": parser.links,
    }


def fetch_page(url: str, client: SafeHttpClient | None = None) -> dict:
    """Fetch and extract one page. Caller must already hold human approval."""
    url = (url or "").strip()
    if not url or len(url) > 2048:
        raise BrowserError("a valid url is required")
    if urlparse(url).scheme != "https":
        raise BrowserError("only https URLs are allowed")
    try:
        result = (client or SafeHttpClient()).get(url)
    except IntegrationError as exc:
        raise BrowserError(str(exc)) from exc
    if result["status"] >= 400:
        raise BrowserError(f"page returned HTTP {result['status']}")
    page = extract_page(result["text"], url)
    return {
        "url": url,
        "status": result["status"],
        "content_type": result["content_type"],
        "bytes": result["bytes"],
        **page,
    }
