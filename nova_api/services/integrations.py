"""Safe outbound HTTP for integrations.

Defences, in order: HTTPS only, explicit host allowlist, DNS resolution
checked against private/reserved ranges (SSRF), redirects refused, hard
timeout, and a hard cap on response size. No credentials are ever attached
here; callers pass only what an approved integration needs.
"""
from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse

import httpx

from nova_api.config import settings


class IntegrationError(ValueError):
    pass


def allowed_hosts() -> list[str]:
    return [h.strip().lower() for h in settings.integration_allowed_hosts.split(",") if h.strip()]


def _host_allowed(host: str, allowlist: list[str]) -> bool:
    host = host.lower().rstrip(".")
    for entry in allowlist:
        entry = entry.lower().rstrip(".")
        if entry.startswith("*."):
            if host.endswith(entry[1:]) and host != entry[2:]:
                return True
        elif host == entry:
            return True
    return False


def _resolve(host: str) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise IntegrationError(f"cannot resolve host: {host}") from exc
    return sorted({info[4][0] for info in infos})


def validate_url(url: str, allowlist: list[str] | None = None,
                 resolver=None) -> str:
    parsed = urlparse(url)
    if parsed.scheme != "https":
        raise IntegrationError("only https URLs are allowed")
    if not parsed.hostname:
        raise IntegrationError("URL has no host")
    if parsed.username or parsed.password:
        raise IntegrationError("URLs with embedded credentials are not allowed")
    if parsed.port not in (None, 443):
        raise IntegrationError("only port 443 is allowed")
    hosts = allowed_hosts() if allowlist is None else allowlist
    if not hosts:
        raise IntegrationError("no integration hosts are allowlisted on this server")
    if not _host_allowed(parsed.hostname, hosts):
        raise IntegrationError(f"host is not allowlisted: {parsed.hostname}")
    resolve = resolver or _resolve
    for raw_ip in resolve(parsed.hostname):
        ip = ipaddress.ip_address(raw_ip)
        if (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_multicast or ip.is_reserved or ip.is_unspecified):
            raise IntegrationError("host resolves to a non-public address")
    return url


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
                    "Accept": "application/json, text/plain, */*;q=0.5",
                }) as response:
                    if 300 <= response.status_code < 400:
                        raise IntegrationError("redirects are not followed")
                    body = bytearray()
                    for chunk in response.iter_bytes():
                        body.extend(chunk)
                        if len(body) > self.max_bytes:
                            raise IntegrationError("response exceeds size limit")
                    return {
                        "status": response.status_code,
                        "content_type": response.headers.get("content-type", ""),
                        "bytes": len(body),
                        "text": bytes(body).decode("utf-8", errors="replace"),
                    }
        except IntegrationError:
            raise
        except httpx.TimeoutException as exc:
            raise IntegrationError("integration request timed out") from exc
        except httpx.HTTPError as exc:
            raise IntegrationError(f"integration request failed: {exc.__class__.__name__}") from exc
