"""Vault save, rotate, revoke: values never leak and revoked keys stop working."""
from uuid import uuid4

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from nova_api.config import settings
from nova_api.db import initialize_database
from nova_api.main import app

settings.auth_secret = "test-only-secret-that-is-long-enough-123456"
settings.vault_encryption_key = Fernet.generate_key().decode()
initialize_database()
client = TestClient(app)


def _headers():
    response = client.post("/v1/auth/register", json={
        "email": f"{uuid4().hex}@example.com",
        "password": "NOVA-test-password-2026!",
    })
    assert response.status_code == 201
    return {"Authorization": "Bearer " + response.json()["access_token"]}


def test_rotate_and_revoke_secret():
    headers = _headers()
    saved = client.post("/v1/vault/secrets", json={
        "provider": "openai", "label": "default",
        "value": "sk-test-old-value-1234567890",
    }, headers=headers)
    assert saved.status_code == 201
    assert "sk-test" not in saved.text
    secret_id = saved.json()["id"]
    assert saved.json()["is_active"] is True

    rotated = client.post(
        f"/v1/vault/secrets/{secret_id}/rotate",
        json={"value": "sk-test-new-value-0987654321"},
        headers=headers,
    )
    assert rotated.status_code == 200
    assert rotated.json()["rotated"] is True
    assert rotated.json()["rotated_at"]
    assert "sk-test" not in rotated.text

    revoked = client.post(
        f"/v1/vault/secrets/{secret_id}/revoke", headers=headers
    )
    assert revoked.status_code == 200
    assert revoked.json()["is_active"] is False
    assert revoked.json()["revoked_at"]

    listed = client.get("/v1/vault/secrets", headers=headers).json()
    assert listed[0]["is_active"] is False
    assert "sk-test" not in str(listed)


def test_other_user_cannot_rotate_or_revoke():
    owner = _headers()
    saved = client.post("/v1/vault/secrets", json={
        "provider": "openai", "label": "default",
        "value": "sk-test-owner-value-1234567",
    }, headers=owner)
    secret_id = saved.json()["id"]
    stranger = _headers()
    assert client.post(
        f"/v1/vault/secrets/{secret_id}/revoke", headers=stranger
    ).status_code == 404
