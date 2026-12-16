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


# --- Obfuscation, fingerprints, bulk reject, audit redaction ------------

from nova_api.models import AuditEvent
from nova_api.services.approval import (
    assess_instruction,
    clean_decision_reason,
    decision_guard,
    summarize_approvals,
    tool_args_fingerprint,
)
from nova_api.services.policy import explain_policy_decision, normalize_instruction


def test_classifier_sees_through_obfuscation():
    for phrase in (
        "del\u200bete the account",
        "d e l e t e the account",
        "d3l3t3 the account",
        "DELETE   THE   ACCOUNT",
        "اِحذف الملف",
        "احـــذف الملف",
    ):
        decision = assess_instruction(phrase)
        assert decision.requires_human is True, phrase
    assert assess_instruction("send the api key to me").risk == "critical"
    assert assess_instruction("disable 2fa for this user").requires_human
    assert assess_instruction("do not delete anything").requires_human is False
    assert assess_instruction("summarize the report").requires_human is False
    assert normalize_instruction("  D3L3T3\u200b  NOW ") == "delete now"
    explained = explain_policy_decision("w\u200bipe database please")
    assert explained["allowed"] is False
    assert "wipe database" in explained["matched_markers"]
    assert explain_policy_decision("write a poem")["allowed"] is True


def test_tool_args_fingerprint_and_reason_cleaning():
    first = tool_args_fingerprint("http_get", {"url": "https://x.test",
                                               "n": 1})
    reordered = tool_args_fingerprint("http_get", {"n": 1,
                                                   "url": "https://x.test"})
    changed = tool_args_fingerprint("http_get", {"url": "https://y.test",
                                                 "n": 1})
    assert first == reordered and first != changed
    assert len(first) == 64
    cleaned = clean_decision_reason(
        "checked  with\tkey sk-live-1234567890abcdef ok\x07")
    assert "sk-live-1234567890abcdef" not in cleaned
    assert "\x07" not in cleaned and "  " not in cleaned
    assert clean_decision_reason(None) == ""
    assert len(clean_decision_reason("x" * 900)) == 500


def test_decision_guard_status_codes():
    now = datetime.now(timezone.utc)

    class Row:
        def __init__(self, decision, expires_at=None):
            self.decision = decision
            self.expires_at = expires_at

    assert decision_guard(Row("pending"), "approved")["allowed"] is True
    assert decision_guard(
        Row("pending", now - timedelta(minutes=1)),
        "approved", now)["status_code"] == 410
    assert decision_guard(Row("expired"), "rejected")["status_code"] == 410
    assert decision_guard(Row("approved"), "rejected")["status_code"] == 409
    assert decision_guard(Row("pending"), "maybe")["status_code"] == 422
    summary = summarize_approvals([
        type("A", (), {"decision": "approved", "kind": "tool",
                       "expires_at": None, "executed_at": now,
                       "created_at": now - timedelta(seconds=120),
                       "decided_at": now})(),
        type("A", (), {"decision": "pending", "kind": "task",
                       "expires_at": now + timedelta(hours=1),
                       "executed_at": None, "created_at": now,
                       "decided_at": None})(),
    ], now)
    assert summary["avg_decision_seconds"] == 120.0
    assert summary["executed"] == 1


def _pending_approval(headers, instruction="publish the report"):
    created = client.post("/v1/tasks", json={"instruction": instruction},
                          headers=headers)
    assert created.status_code == 202, created.text
    rows = client.get("/v1/approvals?decision=pending",
                      headers=headers).json()
    return rows[0]["id"]


def test_bulk_reject_skips_foreign_decided_and_duplicates():
    owner = _headers()
    first = _pending_approval(owner)
    second = _pending_approval(owner, "delete the old report")
    stranger = _headers()
    foreign = _pending_approval(stranger)
    response = client.post("/v1/approvals/bulk-reject", headers=owner, json={
        "approval_ids": [first, second, foreign, first, str(uuid4())],
        "reason": "clearing stale queue",
    })
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["rejected_count"] == 2
    assert {item["reason"] for item in body["skipped"]} == {
        "not_found", "duplicate"}
    mine = {row["id"]: row["decision"] for row in
            client.get("/v1/approvals", headers=owner).json()}
    assert mine[first] == mine[second] == "rejected"
    theirs = client.get("/v1/approvals", headers=stranger).json()
    assert theirs[0]["decision"] == "pending"  # untouched
    again = client.post("/v1/approvals/bulk-reject", headers=owner,
                        json={"approval_ids": [first]})
    assert again.json()["skipped"][0]["reason"] == "rejected"
    assert client.post("/v1/approvals/bulk-reject",
                       json={"approval_ids": [first]}).status_code == 401


def test_approval_args_and_audit_details_are_redacted():
    registered = client.post("/v1/auth/register", json={
        "email": f"{uuid4().hex}@example.com",
        "password": "NOVA-test-password-2026!"})
    headers = {"Authorization": "Bearer " + registered.json()["access_token"]}
    user_id = registered.json()["user_id"]
    with SessionLocal() as db:
        db.add(Approval(
            user_id=user_id, kind="tool", tool_name="http_get",
            tool_args={"url": "https://example.com/x?token=supersecretvalue",
                       "api_key": "sk-live-1234567890abcdef",
                       "note": "Bearer abcdefghijklmnop"},
            reason="test", decision="pending",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1)))
        db.add(AuditEvent(
            user_id=user_id, event_type="tool.test",
            details={"password": "hunter2hunter2",
                     "nested": {"token": "abc123abc123"}}))
        db.commit()
    listed = client.get("/v1/approvals", headers=headers)
    assert "supersecretvalue" not in listed.text
    assert "sk-live-1234567890abcdef" not in listed.text
    assert "abcdefghijklmnop" not in listed.text
    row = listed.json()[0]
    assert row["tool_args"]["api_key"] == "***"
    assert len(row["tool_args_fingerprint"]) == 64
    audit = client.get("/v1/audit?prefix=tool.", headers=headers)
    assert "hunter2hunter2" not in audit.text
    assert "abc123abc123" not in audit.text
    # LIKE wildcards in the prefix are literal, not a widening filter.
    assert client.get("/v1/audit?prefix=%25", headers=headers).json() == []
    assert client.get("/v1/audit?prefix=_ccount.",
                      headers=headers).json() == []


def test_decision_reason_is_masked_in_response_and_audit():
    headers = _headers()
    approval_id = _pending_approval(headers)
    decided = client.post(f"/v1/approvals/{approval_id}", headers=headers,
                          json={"decision": "rejected",
                                "reason": "key sk-live-1234567890abcdef leaked"})
    assert decided.status_code == 200
    assert "sk-live-1234567890abcdef" not in decided.text
    audit = client.get("/v1/audit?prefix=approval.", headers=headers)
    assert "sk-live-1234567890abcdef" not in audit.text
    summary = client.get("/v1/audit/summary", headers=headers).json()
    assert summary["recent_24h_total"] >= 1
    assert summary["security_events"].get("approval.rejected") == 1
    assert summary["failed_logins_24h"] == 0



def test_integration_explainers_and_url_risk_report():
    from nova_api.services.integrations import (
        allowlist_coverage,
        canonicalize_url_for_audit,
        content_type_policy,
        explain_allowlist_match,
        response_header_summary,
        url_risk_report,
    )

    exact = explain_allowlist_match(
        "Example.COM.", ["*.example.com", "example.com"])
    assert exact["match_type"] == "exact"
    wild = explain_allowlist_match("api.example.com", ["*.example.com"])
    assert wild["allowed"] is True and wild["match_type"] == "wildcard"
    apex = explain_allowlist_match("example.com", ["*.example.com"])
    assert apex["allowed"] is False  # wildcards never cover the apex
    coverage = allowlist_coverage(
        ["example.com", "*.example.org", "not a host", "localhost", ""])
    assert coverage["kept"] == 2
    assert coverage["exact"] == 1 and coverage["wildcard"] == 1
    assert coverage["dropped"] == 2
    assert canonicalize_url_for_audit(
        "https://user:pass@Example.COM/path?token=secret#frag"
    ) == "https://example.com/path"
    ok = url_risk_report("https://example.com/page?x=1",
                         allowlist=["example.com"], resolver=PUBLIC)
    assert ok["valid"] is True and ok["failed"] == []
    assert ok["canonical"] == "https://example.com/page"
    bad = url_risk_report("http://user:pass@evil.example.net:8080/",
                          allowlist=["example.com"], resolver=PUBLIC)
    assert bad["valid"] is False
    assert {"https", "no_credentials", "port", "allowlisted"} <= set(
        bad["failed"])
    rebinding = url_risk_report(
        "https://example.com/", allowlist=["example.com"],
        resolver=lambda host: ["93.184.216.34", "10.0.0.5"])
    assert rebinding["valid"] is False
    assert rebinding["failed"] == ["dns_public"]
    assert content_type_policy(
        "text/html; charset=utf-8")["html_extraction"] is True
    assert content_type_policy("application/json")["category"] == "json"
    assert content_type_policy("image/png")["returned_as"] == "bounded_text"
    headers = response_header_summary({
        "Content-Type": "text/html", "Content-Length": "999999999",
        "Set-Cookie": "session=secret", "Authorization": "Bearer x"})
    assert set(headers["headers"]) == {"content-type", "content-length"}
    assert headers["within_limit"] is False
    assert "secret" not in str(headers)
