"""Approvals with expiry/reason, tool approval flow, safe HTTP integration."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from nova_api.config import settings
from nova_api.db import SessionLocal, initialize_database
from nova_api.main import app
from nova_api.models import Approval
from nova_api.services.integrations import IntegrationError, SafeHttpClient, validate_url

settings.auth_secret = "test-only-secret-that-is-long-enough-123456"
initialize_database()
client = TestClient(app)
PUBLIC = lambda host: ["93.184.216.34"]  # noqa: E731


def _headers():
    r = client.post("/v1/auth/register", json={
        "email": f"{uuid4().hex}@example.com",
        "password": "NOVA-test-password-2026!",
    })
    assert r.status_code == 201
    return {"Authorization": "Bearer " + r.json()["access_token"]}


def test_high_risk_tool_creates_approval_then_executes_once(monkeypatch):
    settings.integration_allowed_hosts = "example.com"
    headers = _headers()
    denied = client.post("/v1/tools/http_get/run",
                         json={"args": {"url": "https://example.com/data"}},
                         headers=headers)
    assert denied.status_code == 403
    approval_id = denied.json()["detail"]["approval_id"]

    listed = client.get("/v1/approvals", headers=headers).json()
    mine = [a for a in listed if a["id"] == approval_id][0]
    assert mine["kind"] == "tool" and mine["decision"] == "pending"
    assert mine["expires_at"]

    # Not yet approved: execution refused.
    assert client.post(f"/v1/approvals/{approval_id}/execute",
                       headers=headers).status_code == 403

    decided = client.post(f"/v1/approvals/{approval_id}",
                          json={"decision": "approved", "reason": "checked by owner"},
                          headers=headers)
    assert decided.status_code == 200
    assert decided.json()["decision_reason"] == "checked by owner"

    # Execute with a mocked transport: no real external connection.
    import nova_api.services.integrations as integrations
    real_client = integrations.SafeHttpClient
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, text='{"ok": true}',
                                       headers={"content-type": "application/json"}))
    monkeypatch.setattr(
        integrations, "SafeHttpClient",
        lambda *a, **k: real_client(transport=transport, resolver=PUBLIC))
    executed = client.post(f"/v1/approvals/{approval_id}/execute", headers=headers)
    assert executed.status_code == 200
    assert executed.json()["output"]["status"] == 200
    assert '"ok": true' in executed.json()["output"]["text"]
    # Exactly once.
    assert client.post(f"/v1/approvals/{approval_id}/execute",
                       headers=headers).status_code == 409
    audit = client.get("/v1/audit", headers=headers).json()
    events = [e["event_type"] for e in audit]
    assert "tool.approval_required" in events
    assert "approval.approved" in events
    assert "tool.executed" in events


def test_expired_approval_cannot_be_decided():
    headers = _headers()
    task = client.post("/v1/tasks", json={"instruction": "delete my account please"},
                       headers=headers)
    assert task.status_code == 202
    approvals = client.get("/v1/approvals", headers=headers).json()
    pending = [a for a in approvals if a["decision"] == "pending"][0]
    with SessionLocal() as db:
        row = db.get(Approval, pending["id"])
        row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        db.commit()
    decided = client.post(f"/v1/approvals/{pending['id']}",
                          json={"decision": "approved", "reason": "late"},
                          headers=headers)
    assert decided.status_code == 410
    after = client.get("/v1/approvals", headers=headers).json()
    assert [a for a in after if a["id"] == pending["id"]][0]["decision"] == "expired"


def test_approval_isolated_between_users():
    owner = _headers()
    client.post("/v1/tasks", json={"instruction": "publish the report"},
                headers=owner)
    approval_id = client.get("/v1/approvals", headers=owner).json()[0]["id"]
    stranger = _headers()
    assert client.post(f"/v1/approvals/{approval_id}",
                       json={"decision": "approved"},
                       headers=stranger).status_code == 404
    assert client.get("/v1/approvals", headers=stranger).json() == []


def test_safe_http_rejects_ssrf_and_bad_urls():
    allow = ["example.com", "*.trusted.test"]
    with pytest.raises(IntegrationError):
        validate_url("http://example.com/", allow, PUBLIC)
    with pytest.raises(IntegrationError):
        validate_url("https://evil.test/", allow, PUBLIC)
    with pytest.raises(IntegrationError):
        validate_url("https://example.com:8443/", allow, PUBLIC)
    with pytest.raises(IntegrationError):
        validate_url("https://user:pass@example.com/", allow, PUBLIC)
    # Allowlisted name resolving to a private address = SSRF, refused.
    with pytest.raises(IntegrationError):
        validate_url("https://example.com/", allow, lambda h: ["127.0.0.1"])
    with pytest.raises(IntegrationError):
        validate_url("https://api.trusted.test/", allow, lambda h: ["10.0.0.5"])
    assert validate_url("https://api.trusted.test/x", allow, PUBLIC)


def test_safe_http_size_cap_and_redirect_refusal():
    big = httpx.MockTransport(lambda r: httpx.Response(200, content=b"x" * 5000))
    client_http = SafeHttpClient(allowlist=["example.com"], transport=big,
                                 resolver=PUBLIC, max_bytes=1024)
    with pytest.raises(IntegrationError, match="size limit"):
        client_http.get("https://example.com/big")
    redirect = httpx.MockTransport(
        lambda r: httpx.Response(302, headers={"location": "https://example.com/other"}))
    client_http = SafeHttpClient(allowlist=["example.com"], transport=redirect,
                                 resolver=PUBLIC)
    with pytest.raises(IntegrationError, match="redirect"):
        client_http.get("https://example.com/redir")



def test_is_public_ip_edge_ranges():
    from nova_api.services.integrations import is_public_ip
    assert is_public_ip("93.184.216.34") is True
    assert is_public_ip("2606:4700:4700::1111") is True
    for blocked in (
        "100.64.1.1",          # CGNAT: is_private is False, still blocked
        "100.127.255.254",
        "0.0.0.0", "127.0.0.1", "10.1.2.3", "172.16.0.9", "192.168.1.1",
        "169.254.169.254",     # cloud metadata link-local
        "192.0.2.10", "198.51.100.7", "203.0.113.9",  # documentation
        "198.18.0.5",          # benchmarking
        "224.0.0.1", "255.255.255.255",
        "::1", "fe80::1", "fd00::1", "ff02::1",
        "::ffff:127.0.0.1",    # IPv4-mapped loopback
        "::ffff:10.0.0.1",
        "2002:7f00:0001::1",   # 6to4 embedding 127.0.0.1
        "2001:db8::1", "64:ff9b::a9fe:a9fe",  # NAT64 embedding metadata IP
        "not-an-ip", "", None,
    ):
        assert is_public_ip(blocked) is False, blocked


def test_validate_url_ssrf_edge_cases():
    allow = ["example.com", "*.trusted.test", "93.184.216.34"]
    # Mixed public+private DNS answers poison the whole set.
    with pytest.raises(IntegrationError):
        validate_url("https://example.com/", allow,
                     lambda h: ["93.184.216.34", "127.0.0.1"])
    with pytest.raises(IntegrationError):
        validate_url("https://example.com/", allow, lambda h: ["100.64.0.5"])
    with pytest.raises(IntegrationError):
        validate_url("https://example.com/", allow, lambda h: [])
    with pytest.raises(IntegrationError):
        validate_url("https://example.com/", allow, lambda h: ["garbage"])
    def boom(host):
        raise OSError("dns exploded")
    with pytest.raises(IntegrationError):
        validate_url("https://example.com/", allow, boom)
    # Wildcard covers deep subdomains but never the apex itself.
    assert validate_url("https://a.b.trusted.test/", allow, PUBLIC)
    with pytest.raises(IntegrationError):
        validate_url("https://trusted.test/", allow, PUBLIC)
    # Look-alike hosts do not match.
    with pytest.raises(IntegrationError):
        validate_url("https://example.com.evil.test/", allow, PUBLIC)
    with pytest.raises(IntegrationError):
        validate_url("https://notexample.com/", allow, PUBLIC)
    # Trailing dot and case are the same host.
    assert validate_url("https://EXAMPLE.com./", allow, PUBLIC)
    # Public IP literal works only when allowlisted; private never does.
    assert validate_url("https://93.184.216.34/x", allow, PUBLIC)
    with pytest.raises(IntegrationError):
        validate_url("https://127.0.0.1/x", ["127.0.0.1"], PUBLIC)
    with pytest.raises(IntegrationError):
        validate_url("https://[::1]/x", ["::1"], PUBLIC)


def test_validate_url_shape_edge_cases():
    allow = ["example.com", "localhost", "printer.local", "bad_host.com"]
    for bad in (
        "https://example.com:99999/",        # port out of range
        "https://example.com:abc/",          # non-numeric port
        "https://example.com\\@evil.test/",  # backslash confusion
        "https://example.com/a b",           # embedded space
        " https://example.com/",             # leading whitespace
        "https://localhost/",                # even when allowlisted
        "https://printer.local/",            # mDNS suffix
        "https://bad_host.com/",             # underscore label
        "https://123.456/",                  # numeric TLD = IP in disguise
        "ftp://example.com/",
        "https:///path-only",
        "",
    ):
        with pytest.raises(IntegrationError):
            validate_url(bad, allow, PUBLIC)


def test_allowlist_normalisation_fails_closed():
    from nova_api.services.integrations import normalize_allowlist
    assert normalize_allowlist([
        "https://API.Example.com:443/path", "*.Trusted.Test", "example.com",
        "example.com", "bad_label", "localhost", "", "  ",
        "2606:4700:4700::1111",
    ]) == ["api.example.com", "*.trusted.test", "example.com",
           "2606:4700:4700::1111"]
    assert normalize_allowlist(None) == []
    assert normalize_allowlist(["*.*.example.com", "*.com"]) == []


def test_safe_http_headers_charset_and_declared_size():
    body = "café".encode("iso-8859-1")
    transport = httpx.MockTransport(lambda r: httpx.Response(
        200, content=body,
        headers={"content-type": "text/plain; charset=iso-8859-1",
                 "etag": '"abc"', "set-cookie": "session=secret"}))
    http = SafeHttpClient(allowlist=["example.com"], transport=transport,
                          resolver=PUBLIC)
    result = http.get("https://example.com/cafe")
    assert result["text"] == "café"
    assert result["headers"]["etag"] == '"abc"'
    assert "set-cookie" not in result["headers"]  # never surfaced
    declared_big = httpx.MockTransport(lambda r: httpx.Response(
        200, content=b"small", headers={"content-length": "999999"}))
    http = SafeHttpClient(allowlist=["example.com"], transport=declared_big,
                          resolver=PUBLIC, max_bytes=1024)
    with pytest.raises(IntegrationError, match="size limit"):
        http.get("https://example.com/big")
