"""Login throttling, unique tokens, and logout-from-all-devices."""
from uuid import uuid4

from fastapi.testclient import TestClient

from nova_api.config import settings
from nova_api.db import initialize_database
from nova_api.main import app

settings.auth_secret = "test-only-secret-that-is-long-enough-123456"
initialize_database()
client = TestClient(app)


def _register():
    email = f"{uuid4().hex}@example.com"
    payload = {"email": email, "password": "NOVA-test-password-2026!"}
    response = client.post("/v1/auth/register", json=payload)
    assert response.status_code == 201
    return payload, response.json()["access_token"]


def _headers(token):
    return {"Authorization": "Bearer " + token}


def test_each_login_token_is_unique():
    payload, first = _register()
    second = client.post("/v1/auth/login", json=payload).json()["access_token"]
    assert first != second


def test_logout_all_invalidates_every_token():
    payload, first = _register()
    second = client.post("/v1/auth/login", json=payload).json()["access_token"]
    assert client.post("/v1/auth/logout-all", headers=_headers(first)).status_code == 204
    assert client.get("/v1/tasks", headers=_headers(first)).status_code == 401
    assert client.get("/v1/tasks", headers=_headers(second)).status_code == 401
    third = client.post("/v1/auth/login", json=payload).json()["access_token"]
    assert client.get("/v1/tasks", headers=_headers(third)).status_code == 200


def test_login_throttling_blocks_repeated_failures():
    payload, _ = _register()
    wrong = {"email": payload["email"], "password": "wrong-password-2026!"}
    statuses = [client.post("/v1/auth/login", json=wrong).status_code for _ in range(6)]
    assert statuses[:5] == [401] * 5
    assert statuses[5] == 429
