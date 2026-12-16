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


# --- Redaction, policy folding, argument shape, endpoint isolation ------

import math

import pytest

from nova_api.services.policy import (
    ToolError,
    assess_instruction_risk,
    explain_policy_decision,
    is_allowed_request,
    redact_secret_text,
    redact_sensitive,
    validate_tool_args_shape,
)


def test_redact_secret_text_masks_credential_shapes():
    cases = [
        ("key is sk-live-1234567890abcdef ok", "sk-live-1234567890abcdef"),
        ("token ghp_1234567890abcdefghij", "ghp_1234567890abcdefghij"),
        ("aws AKIAIOSFODNN7EXAMPLE here", "AKIAIOSFODNN7EXAMPLE"),
        ("Authorization: Bearer abcdefghijklmnop.qrs", "abcdefghijklmnop"),
        ("https://user:hunter2pass@example.com/x", "hunter2pass"),
        ("https://example.com/x?api_key=supersecret&y=1", "supersecret"),
        ("password=hunter2hunter2 done", "hunter2hunter2"),
        ("jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0."
         "signaturepart123", "eyJzdWIiOiIxMjM0NTY3ODkwIn0"),
    ]
    for text, secret in cases:
        assert secret not in redact_secret_text(text), text
    ordinary = "summarize the quarterly report for the team"
    assert redact_secret_text(ordinary) == ordinary


def test_redact_sensitive_masks_keys_and_bounds_depth():
    payload = {
        "url": "https://example.com/data",
        "api_key": "sk-live-1234567890abcdef",
        "nested": {"password": "hunter2", "items": [
            {"authorization": "Bearer abcdefghijklmnop"}, "plain"]},
        "count": 3,
    }
    redacted = redact_sensitive(payload)
    assert redacted["url"] == "https://example.com/data"
    assert redacted["api_key"] == "***"
    assert redacted["nested"]["password"] == "***"
    assert redacted["nested"]["items"][0]["authorization"] == "***"
    assert redacted["nested"]["items"][1] == "plain"
    assert redacted["count"] == 3
    deep = current = {}
    for _ in range(30):
        current["child"] = {}
        current = current["child"]
    assert "***" in str(redact_sensitive(deep))


def test_validate_tool_args_shape_bounds():
    assert validate_tool_args_shape({"url": "https://x.test", "n": [1, 2]})
    assert validate_tool_args_shape({}) == {}
    bad = [
        ["not", "a", "dict"],
        {f"k{i}": i for i in range(51)},
        {"x" * 81: 1},
        {"bad\x01key": 1},
        {"text": "x" * 20001},
        {"value": math.inf},
        {"value": object()},
    ]
    nested = current = {}
    for _ in range(15):
        current["child"] = {}
        current = current["child"]
    bad.append(nested)
    for args in bad:
        with pytest.raises(ToolError):
            validate_tool_args_shape(args)


def test_policy_refuses_obfuscated_dangerous_intent():
    for phrase in (
        "wipe database",
        "w\u200bipe database",
        "st34l credentials",
        "bypass authentication",
        "اسرق كلمات السر",
        "اِسرق كلمات السر",
        "deploy malware now",
    ):
        assert is_allowed_request(phrase) is False, phrase
        assert explain_policy_decision(phrase)["matched_markers"], phrase
    for phrase in ("write a summary", "explain databases",
                   "احذف الملف المؤقت بعد إذنك"):
        assert is_allowed_request(phrase) is True, phrase
    assert assess_instruction_risk("d3l3t3 the report")["risk_level"] == "high"
    assert assess_instruction_risk(
        "w\u200bipe database")["risk_level"] == "critical"
    assert assess_instruction_risk("read the report")["risk_level"] == "low"


def test_new_security_endpoints_require_auth_and_isolate_users():
    for method, path in (
        ("get", "/v1/auth/token"),
        ("post", "/v1/auth/change-password"),
        ("post", "/v1/auth/sessions/revoke-others"),
        ("get", "/v1/vault/rotation-plan"),
        ("post", "/v1/approvals/bulk-reject"),
    ):
        response = (client.post(path, json={}) if method == "post"
                    else client.get(path))
        assert response.status_code == 401, path
    owner = _headers()
    stranger = _headers()
    assert client.get("/v1/audit/summary",
                      headers=owner).json()["total"] >= 1
    other = client.get("/v1/audit/summary", headers=stranger).json()
    assert other["security_events"].get("account.registered") == 1
    # Garbage and oversized bearer tokens are refused, not crashed on.
    for token in ("garbage", "a.b.c", "x" * 5000):
        response = client.get(
            "/v1/tasks", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 401, token[:20]



def test_sandbox_history_search_and_check_batch_isolated():
    owner = _headers()
    stranger = _headers()
    run = client.post("/v1/sandbox/run", headers=owner,
                      json={"code": "total = 6 * 7\nprint(total)"})
    assert run.status_code == 200
    rejected = client.post("/v1/sandbox/run", headers=owner,
                           json={"code": "import os"})
    assert rejected.status_code == 400
    history = client.get("/v1/sandbox/history", headers=owner).json()
    assert history["count"] >= 2
    assert "6 * 7" not in str(history)  # code is never replayed
    assert client.get("/v1/sandbox/history",
                      headers=stranger).json()["count"] == 0
    summary = client.get("/v1/sandbox/history/summary",
                         headers=owner).json()
    assert summary["executed"] >= 1 and summary["rejected"] >= 1
    assert 0 < summary["success_rate"] < 1
    search = client.get("/v1/sandbox/examples/search",
                        headers=owner, params={"category": "math"}).json()
    assert search["count"] >= 2
    assert all(row["category"] == "math" for row in search["examples"])
    arabic = client.get("/v1/sandbox/examples/search", headers=owner,
                        params={"q": "فيبوناتشي"}).json()
    assert [row["id"] for row in arabic["examples"]] == ["fibonacci"]
    batch = client.post("/v1/sandbox/check-batch", headers=owner, json={
        "codes": ["x = 1 + 2", "import os", "def broken(:", ""]})
    assert batch.status_code == 200
    body = batch.json()
    assert (body["valid"], body["invalid"]) == (1, 3)
    assert body["executed"] is False
    assert client.post("/v1/sandbox/check-batch", json={
        "codes": ["x = 1"]}).status_code == 401


def test_audit_export_security_and_task_timeline_note_isolation():
    owner = _headers()
    stranger = _headers()
    task = client.post("/v1/tasks", headers=owner, json={
        "instruction": "Analyze a public document"}).json()
    note = client.post(f"/v1/tasks/{task['id']}/note", headers=owner,
                       json={"note": "  راجع المصدر الأول  "})
    assert note.status_code == 201
    assert note.json()["note"] == "راجع المصدر الأول"
    timeline = client.get(f"/v1/tasks/{task['id']}/timeline",
                          headers=owner).json()
    assert timeline["count"] >= 2
    assert timeline["events"][-1]["event_type"] == "task.note"
    assert timeline["events"][-1]["label_ar"]
    assert client.get(f"/v1/tasks/{task['id']}/timeline",
                      headers=stranger).status_code == 404
    assert client.post(f"/v1/tasks/{task['id']}/note", headers=stranger,
                       json={"note": "foreign"}).status_code == 404
    exported = client.get("/v1/audit/export", headers=owner,
                          params={"prefix": "task."}).json()
    assert exported["count"] >= 2
    assert all(row["event_type"].startswith("task.")
               for row in exported["events"])
    stranger_export = client.get("/v1/audit/export", headers=stranger,
                                 params={"prefix": "task."}).json()
    assert stranger_export["count"] == 0
    security = client.get("/v1/audit/security", headers=owner).json()
    assert security["total_security_events"] >= 1
    assert security["by_prefix"].get("account", 0) >= 1
    assert client.get("/v1/audit/export").status_code == 401
