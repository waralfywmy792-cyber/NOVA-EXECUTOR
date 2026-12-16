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
