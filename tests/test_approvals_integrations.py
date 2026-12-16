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
