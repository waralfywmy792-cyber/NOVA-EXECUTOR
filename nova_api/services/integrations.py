"""Safe outbound HTTP for integrations.

Defences, in order: HTTPS only, explicit host allowlist, DNS resolution
checked against private/reserved ranges (SSRF), redirects refused, hard
timeout, and a hard cap on response size. No credentials are ever attached
here; callers pass only what an approved integration needs.

Refused even when a name is allowlisted: localhost and mDNS/internal
suffixes, malformed host labels, URLs with whitespace/control characters
or backslashes, embedded credentials, non-443 ports, empty or invalid DNS
answers, and answer sets mixing public with non-public addresses. Address
checks unwrap IPv4-mapped IPv6, 6to4 and Teredo forms, and explicitly
block ranges ``ipaddress`` does not call private (notably CGNAT
100.64.0.0/10, whose ``is_private`` is False in CPython).
"""
from __future__ import annotations

import ipaddress
import re
import socket
from urllib.parse import urlparse

import httpx

from nova_api.config import settings


class IntegrationError(ValueError):
    pass


_BLOCKED_NETWORKS = tuple(ipaddress.ip_network(cidr) for cidr in (
    "0.0.0.0/8", "100.64.0.0/10", "192.0.0.0/24", "192.0.2.0/24",
    "192.88.99.0/24", "198.18.0.0/15", "198.51.100.0/24",
    "203.0.113.0/24", "240.0.0.0/4",
    "::/128", "::1/128", "64:ff9b::/96", "64:ff9b:1::/48", "100::/64",
    "2001::/32", "2001:2::/48", "2001:db8::/32", "2002::/16",
    "fc00::/7", "fe80::/10", "ff00::/8",
))
_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa",
                     ".lan", ".intranet", ".corp")
_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_SAFE_RESPONSE_HEADERS = ("content-type", "content-length", "etag",
                          "last-modified", "cache-control", "expires")


def _idna(host: str) -> str:
    """Normalise a host to lowercase ASCII (punycode), '' when invalid."""
    host = host.strip().lower().rstrip(".")
    if not host or len(host) > 253:
        return ""
    try:
        return host.encode("idna").decode("ascii")
    except (UnicodeError, ValueError):
        return ""


def normalize_allowlist(entries) -> list[str]:
    """Clean allowlist entries; malformed ones drop out (fail closed).

    Exact hosts and ``*.example.com`` wildcards are kept. Entries pasted
    as URLs are reduced to their host so a configuration slip cannot
    silently widen the list; bare single labels are never public hosts.
    """
    cleaned: list[str] = []
    for raw in entries or []:
        entry = str(raw).strip().lower()
        if not entry:
            continue
        if "://" in entry:
            entry = urlparse(entry).hostname or ""
        entry = entry.split("/")[0].rstrip(".").strip("[]")
        if entry.count(":") == 1:
            entry = entry.split(":")[0]  # host:port; IPv6 literals keep colons
        wildcard = entry.startswith("*.")
        host = _idna(entry[2:] if wildcard else entry)
        if not host or "*" in host or "_" in host:
            continue
        try:
            ipaddress.ip_address(host)
        except ValueError:
            labels = host.split(".")
            if len(labels) < 2 or any(
                    not _LABEL_RE.match(label) for label in labels):
                continue
        value = f"*.{host}" if wildcard else host
        if value not in cleaned:
            cleaned.append(value)
    return cleaned


def allowed_hosts() -> list[str]:
    return normalize_allowlist(settings.integration_allowed_hosts.split(","))


def _host_allowed(host: str, allowlist: list[str]) -> bool:
    host = _idna(host)
    if not host:
        return False
    for entry in normalize_allowlist(allowlist):
        if entry.startswith("*."):
            # Wildcards cover subdomains at any depth, never the apex.
            if host.endswith(entry[1:]) and host != entry[2:]:
                return True
        elif host == entry:
            return True
    return False


def _embedded_ipv4(ip) -> list:
    found = []
    for attr in ("ipv4_mapped", "sixtofour"):
        value = getattr(ip, attr, None)
        if value is not None:
            found.append(value)
    teredo = getattr(ip, "teredo", None)
    if teredo is not None:
        found.extend(teredo)
    return found


def is_public_ip(raw) -> bool:
    """True only for a globally routable unicast address."""
    try:
        ip = ipaddress.ip_address(str(raw).strip())
    except ValueError:
        return False
    for candidate in [ip, *_embedded_ipv4(ip)]:
        if (candidate.is_private or candidate.is_loopback
                or candidate.is_link_local or candidate.is_multicast
                or candidate.is_reserved or candidate.is_unspecified
                or getattr(candidate, "is_site_local", False)):
            return False
        if any(candidate.version == net.version and candidate in net
               for net in _BLOCKED_NETWORKS):
            return False
    return True


def _resolve(host: str) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError) as exc:
        raise IntegrationError(f"cannot resolve host: {host}") from exc
    return sorted({info[4][0] for info in infos})


def _check_host_shape(host: str) -> str:
    """Validate hostname labels / IP literal; returns the ASCII host."""
    ascii_host = _idna(host)
    if not ascii_host:
        raise IntegrationError("URL host is not a valid hostname")
    if ascii_host == "localhost" or ascii_host.endswith(_BLOCKED_SUFFIXES):
        raise IntegrationError("local and internal hostnames are not allowed")
    try:
        ipaddress.ip_address(ascii_host)
        return ascii_host  # IP literal; public-ness checked by caller
    except ValueError:
        pass
    labels = ascii_host.split(".")
    if (len(labels) < 2 or "_" in ascii_host
            or any(not _LABEL_RE.match(label) for label in labels)
            or labels[-1].isdigit()):
        # A numeric final label (https://123.456/) is reinterpreted as an
        # IP address by browsers, so it is never a public hostname here.
        raise IntegrationError("URL host is not a valid public hostname")
    return ascii_host


def validate_url(url: str, allowlist: list[str] | None = None,
                 resolver=None) -> str:
    if not isinstance(url, str) or not url or len(url) > 2048:
        raise IntegrationError("a valid url is required")
    if (url != url.strip() or "\\" in url
            or any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in url)):
        raise IntegrationError("URL contains whitespace or control characters")
    parsed = urlparse(url)
    if parsed.scheme.lower() != "https":
        raise IntegrationError("only https URLs are allowed")
    if not parsed.hostname:
        raise IntegrationError("URL has no host")
    if parsed.username or parsed.password:
        raise IntegrationError("URLs with embedded credentials are not allowed")
    try:
        port = parsed.port
    except ValueError as exc:  # out-of-range or non-numeric port
        raise IntegrationError("URL port is invalid") from exc
    if port not in (None, 443):
        raise IntegrationError("only port 443 is allowed")
    host = _check_host_shape(parsed.hostname)
    hosts = allowed_hosts() if allowlist is None else normalize_allowlist(allowlist)
    if not hosts:
        raise IntegrationError("no integration hosts are allowlisted on this server")
    if not _host_allowed(host, hosts):
        raise IntegrationError(f"host is not allowlisted: {host}")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        # IP literal: no DNS involved, and private literals stay refused
        # even if somebody allowlisted them by mistake.
        if not is_public_ip(host):
            raise IntegrationError("host is a non-public address")
        return url
    resolve = resolver or _resolve
    try:
        answers = resolve(host)
    except IntegrationError:
        raise
    except Exception as exc:  # resolver failure must fail closed
        raise IntegrationError(f"cannot resolve host: {host}") from exc
    if not answers:
        raise IntegrationError(f"cannot resolve host: {host}")
    for raw_ip in answers:
        if not is_public_ip(raw_ip):
            # One bad answer poisons the set: mixed public/private
            # answers are a classic DNS-rebinding SSRF bypass.
            raise IntegrationError("host resolves to a non-public address")
    return url


def integration_policy() -> dict:
    """Non-secret outbound-policy summary, safe for signed-in users."""
    return {
        "https_only": True,
        "read_only": True,
        "approval_required": True,
        "redirects_followed": False,
        "allowlisted_hosts": len(allowed_hosts()),
        "timeout_seconds": settings.integration_timeout_seconds,
        "max_response_bytes": settings.integration_max_response_bytes,
        "max_text_chars": settings.browser_max_text_chars,
        "max_links": settings.browser_max_links,
    }


def _decode(body: bytes, content_type: str) -> str:
    charset = ""
    for part in content_type.split(";")[1:]:
        part = part.strip()
        if part.lower().startswith("charset="):
            charset = part.split("=", 1)[1].strip().strip('"')
    for encoding in (charset, "utf-8"):
        if not encoding:
            continue
        try:
            return body.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return body.decode("utf-8", errors="replace")


class SafeHttpClient:
    """GET-only client; transport/resolver are injectable for tests."""

    def __init__(self, allowlist: list[str] | None = None, transport=None,
                 resolver=None, timeout: float | None = None,
                 max_bytes: int | None = None):
        self.allowlist = allowlist
        self.transport = transport
        self.resolver = resolver
        self.timeout = timeout or settings.integration_timeout_seconds
        self.max_bytes = max_bytes or settings.integration_max_response_bytes

    def get(self, url: str) -> dict:
        validate_url(url, self.allowlist, self.resolver)
        try:
            with httpx.Client(
                transport=self.transport,
                timeout=self.timeout,
                follow_redirects=False,
            ) as client:
                with client.stream("GET", url, headers={
                    "User-Agent": "NOVA-EXECUTOR/0.5",
                    "Accept": "text/html, application/json, text/plain, */*;q=0.5",
                }) as response:
                    if 300 <= response.status_code < 400:
                        raise IntegrationError("redirects are not followed")
                    declared = response.headers.get("content-length", "")
                    if declared.isdigit() and int(declared) > self.max_bytes:
                        raise IntegrationError("response exceeds size limit")
                    body = bytearray()
                    for chunk in response.iter_bytes():
                        body.extend(chunk)
                        if len(body) > self.max_bytes:
                            raise IntegrationError("response exceeds size limit")
                    content_type = response.headers.get("content-type", "")
                    return {
                        "status": response.status_code,
                        "content_type": content_type,
                        "bytes": len(body),
                        "text": _decode(bytes(body), content_type),
                        "headers": {
                            name: response.headers[name]
                            for name in _SAFE_RESPONSE_HEADERS
                            if name in response.headers
                        },
                    }
        except IntegrationError:
            raise
        except httpx.TimeoutException as exc:
            raise IntegrationError("integration request timed out") from exc
        except httpx.HTTPError as exc:
            raise IntegrationError(
                f"integration request failed: {exc.__class__.__name__}") from exc


# ---------------------------------------------------------------------------
# Explainable outbound policy: structured, non-raising reports a UI or an
# audit log can show without weakening validate_url, which stays the one
# gate every real fetch must pass.
# ---------------------------------------------------------------------------


def explain_allowlist_match(host: str, allowlist: list[str] | None = None) -> dict:
    """Which allowlist entry covers ``host``, if any (exact beats wildcard)."""
    ascii_host = _idna(host or "")
    entries = (allowed_hosts() if allowlist is None
               else normalize_allowlist(allowlist))
    if not ascii_host:
        return {"host": ascii_host, "allowed": False, "matched": None,
                "match_type": None, "allowlisted_hosts": len(entries)}
    for entry in entries:
        if not entry.startswith("*.") and ascii_host == entry:
            return {"host": ascii_host, "allowed": True,
                    "matched": entry, "match_type": "exact",
                    "allowlisted_hosts": len(entries)}
    for entry in entries:
        if entry.startswith("*.") and ascii_host.endswith(entry[1:]) \
                and ascii_host != entry[2:]:
            return {"host": ascii_host, "allowed": True,
                    "matched": entry, "match_type": "wildcard",
                    "allowlisted_hosts": len(entries)}
    return {"host": ascii_host, "allowed": False, "matched": None,
            "match_type": None, "allowlisted_hosts": len(entries)}


def allowlist_coverage(entries) -> dict:
    """How a raw allowlist parses: kept, wildcard, dropped (fail closed)."""
    raw = [str(entry) for entry in (entries or []) if str(entry).strip()]
    cleaned = normalize_allowlist(raw)
    return {
        "provided": len(raw),
        "kept": len(cleaned),
        "exact": sum(1 for entry in cleaned
                     if not entry.startswith("*.")),
        "wildcard": sum(1 for entry in cleaned
                        if entry.startswith("*.")),
        "dropped": max(0, len(raw) - len(cleaned)),
        "entries": cleaned,
    }


def canonicalize_url_for_audit(url: str) -> str:
    """Host + path only: no credentials, query or fragment ever logged."""
    try:
        parsed = urlparse(str(url or "").strip())
    except ValueError:
        return ""
    host = _idna(parsed.hostname or "")
    if not host:
        return ""
    scheme = (parsed.scheme or "https").lower()
    path = parsed.path or "/"
    if len(path) > 200:
        path = path[:200] + "..."
    return f"{scheme}://{host}{path}"


def url_risk_report(url: str, allowlist: list[str] | None = None,
                    resolver=None) -> dict:
    """Structured pre-flight: every check named, nothing fetched.

    Mirrors validate_url's rules but reports instead of raising, so a
    client can show all problems at once.  DNS is only consulted when
    the shape and allowlist already pass, exactly like the real gate.
    """
    checks: list[dict] = []

    def check(code: str, ok: bool, detail: str) -> bool:
        checks.append({"code": code, "ok": bool(ok), "detail": detail})
        return bool(ok)

    raw = url if isinstance(url, str) else ""
    shape_ok = check(
        "shape", bool(raw) and len(raw) <= 2048
        and raw == raw.strip() and "\\" not in raw
        and not any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in raw),
        "URL is present, bounded and free of whitespace/control bytes")
    parsed = urlparse(raw) if shape_ok else urlparse("")
    check("https", parsed.scheme.lower() == "https",
          "only https URLs are allowed")
    check("no_credentials", not parsed.username and not parsed.password,
          "embedded credentials are refused")
    try:
        port = parsed.port
        port_ok = port in (None, 443)
    except ValueError:
        port_ok = False
    check("port", port_ok, "only port 443 is allowed")
    host = ""
    try:
        host = _check_host_shape(parsed.hostname or "")
        host_ok = True
    except IntegrationError:
        host_ok = False
    check("public_host_shape", host_ok,
          "host is a valid public hostname or IP literal")
    match = explain_allowlist_match(host, allowlist) if host else {
        "allowed": False, "matched": None, "match_type": None}
    check("allowlisted", bool(match["allowed"]),
          "host is on the integration allowlist")
    dns_ok = None
    if host and match["allowed"]:
        try:
            validate_url(raw, allowlist, resolver)
            dns_ok = True
        except IntegrationError:
            dns_ok = False
        check("dns_public", dns_ok,
              "every DNS answer is a public address")
    valid = all(row["ok"] for row in checks)
    return {
        "valid": valid,
        "host": host or None,
        "canonical": canonicalize_url_for_audit(raw),
        "allowlist_match": match,
        "checks": checks,
        "failed": [row["code"] for row in checks if not row["ok"]],
        "fetched": False,
        "requires_approval": True,
    }


def content_type_policy(content_type: str | None) -> dict:
    """How the browser agent will treat a response content type."""
    value = (content_type or "").split(";", 1)[0].strip().lower()
    if "html" in value or "xhtml" in value or not value:
        category, extractable = "html", True
    elif value == "application/json" or value.endswith("+json"):
        category, extractable = "json", False
    elif value.startswith("text/"):
        category, extractable = "text", False
    elif value.startswith("image/"):
        category, extractable = "image", False
    else:
        category, extractable = "other", False
    return {
        "content_type": value or None,
        "category": category,
        "html_extraction": extractable,
        "returned_as": "structured_page" if extractable else "bounded_text",
    }


def response_header_summary(headers) -> dict:
    """Safe response headers only, with a parsed declared length."""
    safe: dict[str, str] = {}
    declared = None
    for name, value in dict(headers or {}).items():
        key = str(name).lower()
        if key not in _SAFE_RESPONSE_HEADERS:
            continue
        safe[key] = str(value)[:200]
        if key == "content-length" and str(value).strip().isdigit():
            declared = int(str(value).strip())
    return {
        "headers": safe,
        "declared_bytes": declared,
        "within_limit": (declared is None
                         or declared <= settings.integration_max_response_bytes),
        "max_response_bytes": settings.integration_max_response_bytes,
    }
