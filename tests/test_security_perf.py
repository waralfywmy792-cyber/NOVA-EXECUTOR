"""Security headers, request-size limits, user isolation, light load."""
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from fastapi.testclient import TestClient

from nova_api.config import settings
from nova_api.db import initialize_database
from nova_api.main import app

settings.auth_secret = "test-only-secret-that-is-long-enough-123456"
initialize_database()
client = TestClient(app)


def _headers():
    r = client.post("/v1/auth/register", json={
        "email": f"{uuid4().hex}@example.com",
        "password": "NOVA-test-password-2026!",
    })
    assert r.status_code == 201
    return {"Authorization": "Bearer " + r.json()["access_token"]}


def test_security_headers_present():
    r = client.get("/health")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert r.headers["referrer-policy"] == "strict-origin-when-cross-origin"
    api = client.get("/v1/tools", headers=_headers())
    assert api.headers["cache-control"] == "no-store"


def test_oversized_request_rejected():
    headers = _headers()
    big = {"instruction": "x" * (settings.max_request_bytes + 100)}
    r = client.post("/v1/tasks", json=big, headers=headers)
    assert r.status_code == 413


def test_unauthenticated_and_cross_user_isolation():
    assert client.get("/v1/memory").status_code == 401
    assert client.get("/v1/approvals").status_code == 401
    assert client.get("/v1/audit").status_code == 401
    owner = _headers()
    created = client.post("/v1/memory", json={
        "title": "private note", "content": "owner only", "tags": ["secret"],
    }, headers=owner)
    assert created.status_code == 201
    stranger = _headers()
    assert client.get(f"/v1/memory/{created.json()['id']}",
                      headers=stranger).status_code == 404
    assert client.get("/v1/memory", headers=stranger).json()["memories"] == []
    assert client.get("/v1/audit", headers=stranger).json() != \
        client.get("/v1/audit", headers=owner).json()


def test_light_load_health_and_tools():
    headers = _headers()

    def hit(i):
        if i % 2:
            return client.get("/health").status_code
        return client.get("/v1/tools", headers=headers).status_code

    start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=8) as pool:
        statuses = list(pool.map(hit, range(80)))
    elapsed = time.perf_counter() - start
    assert statuses == [200] * 80
    assert elapsed < 20  # generous ceiling; catches pathological slowness only



def test_health_and_readiness_are_deep_but_secret_free():
    health = client.get("/health")
    assert health.status_code == 200
    body = health.json()
    assert body["status"] == "ok" and body["version"]
    assert body["uptime_seconds"] >= 0
    assert client.get("/health/live").json()["status"] == "ok"
    ready = client.get("/ready")
    assert ready.status_code == 200
    body = ready.json()
    assert body["status"] == "ready"
    assert body["database"] == "connected"
    assert body["database_latency_ms"] >= 0
    assert body["database_tables"] > 0
    config = body["configuration"]
    assert isinstance(config["auth_secret_configured"], bool)
    assert isinstance(config["integration_hosts_allowlisted"], int)
    assert isinstance(body["degraded"], list)
    # Configuration is reported as booleans/counts only.
    assert settings.auth_secret not in ready.text


def test_metrics_derived_views():
    headers = _headers()
    assert client.get("/v1/metrics").status_code == 401
    data = client.get("/v1/metrics", headers=headers).json()
    assert data["generated_at"]
    assert data["database_latency_ms"] >= 0
    derived = data["derived"]
    assert 0 <= derived["error_rate_percent"] <= 100
    assert derived["attention"]["pending_approvals"] >= 0
    assert data["tools"]["total"] > 50
    assert data["tools"]["approval_required"] >= 2
    assert data["sandbox"]["imports_allowed"] is False
    assert data["integrations"]["https_only"] is True
    assert data["integrations"]["redirects_followed"] is False


def test_tools_filter_detail_and_summary():
    headers = _headers()
    all_tools = client.get("/v1/tools", headers=headers).json()
    assert all_tools["count"] == len(all_tools["tools"])
    assert all_tools["summary"]["total"] == all_tools["count"]
    high = client.get("/v1/tools?risk=high", headers=headers).json()
    assert high["count"] >= 2
    assert all(t["risk"] == "high" and t["requires_approval"]
               for t in high["tools"])
    safe = client.get("/v1/tools?requires_approval=false",
                      headers=headers).json()
    assert safe["count"] > 50
    assert all(not t["requires_approval"] for t in safe["tools"])
    found = client.get("/v1/tools?q=browser", headers=headers).json()
    assert any(t["name"] == "browser_fetch" for t in found["tools"])
    category = client.get("/v1/tools?category=integration",
                          headers=headers).json()
    assert category["count"] >= 2
    assert client.get("/v1/tools?risk=extreme",
                      headers=headers).status_code == 400
    summary = client.get("/v1/tools/summary", headers=headers).json()
    assert summary["summary"]["total"] == all_tools["count"]
    detail = client.get("/v1/tools/calc", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["tool"]["name"] == "calc"
    assert client.get("/v1/tools/no_such_tool",
                      headers=headers).status_code == 404
    assert client.get("/v1/tools/calc").status_code == 401


def test_tool_run_reports_duration_and_rejects_bad_names():
    headers = _headers()
    run = client.post("/v1/tools/calc/run", headers=headers,
                      json={"args": {"expression": "6*7"}})
    assert run.status_code == 200
    assert run.json()["duration_ms"] >= 0
    bad = client.post("/v1/tools/Calc!/run", headers=headers,
                      json={"args": {}})
    assert bad.status_code == 400
    unknown = client.post("/v1/tools/no_such_tool/run", headers=headers,
                          json={"args": {}})
    assert unknown.status_code == 400


def test_sandbox_limits_and_syntax_check():
    headers = _headers()
    assert client.get("/v1/sandbox/limits").status_code == 401
    limits = client.get("/v1/sandbox/limits", headers=headers).json()["limits"]
    assert limits["max_code_chars"] == 4000
    assert limits["imports_allowed"] is False
    assert limits["network_allowed"] is False
    ok = client.post("/v1/sandbox/check", headers=headers,
                     json={"code": "def f(x):\n    return x + 1\nprint(f(2))"})
    assert ok.status_code == 200
    body = ok.json()
    assert body["valid_syntax"] is True
    assert body["executed"] is False
    assert body["functions"] == ["f"]
    assert body["would_run"] is True
    blocked = client.post("/v1/sandbox/check", headers=headers,
                          json={"code": "import os\nprint(os.getcwd())"})
    assert blocked.json()["blocked_imports"] == ["os"]
    assert blocked.json()["would_run"] is False
    broken = client.post("/v1/sandbox/check", headers=headers,
                         json={"code": "def broken(:\n"})
    assert broken.json()["valid_syntax"] is False
    assert broken.json()["error"]
    run = client.post("/v1/sandbox/run", headers=headers,
                      json={"code": "print(6 * 7)"})
    assert run.status_code == 200
    assert run.json()["output"].strip() == "42"
    assert run.json()["duration_ms"] >= 0
    assert run.json()["output_chars"] >= 2
