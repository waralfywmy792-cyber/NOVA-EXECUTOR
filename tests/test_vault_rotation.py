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


# --- Rotation age/health, value warnings, isolation ------------------------

from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from nova_api.db import SessionLocal
from nova_api.models import VaultSecret
from nova_api.services.vault import (
    assess_secret_value,
    secret_age_info,
    vault_health,
)

REAL_LOOKING = "sk-live-9f8e7d6c5b4a3210fedcba98"


def _save(headers, value=REAL_LOOKING, label="default"):
    response = client.post("/v1/vault/secrets", json={
        "provider": "openai", "label": label, "value": value,
    }, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def _backdate(secret_id, days):
    with SessionLocal() as db:
        row = db.scalar(select(VaultSecret).where(
            VaultSecret.id == secret_id))
        past = datetime.now(timezone.utc) - timedelta(days=days)
        row.created_at = past
        row.updated_at = past
        row.rotated_at = None
        db.commit()


def test_saved_secret_reports_age_and_rotation_deadline():
    headers = _headers()
    saved = _save(headers)
    assert saved["rotation_status"] == "fresh"
    assert saved["age_days"] == 0 and saved["never_rotated"] is True
    assert saved["days_until_rotation"] >= 89
    assert saved["rotation_due_at"]
    assert REAL_LOOKING not in str(saved)
    fetched = client.get(f"/v1/vault/secrets/{saved['id']}",
                         headers=headers)
    assert fetched.status_code == 200
    assert fetched.json()["id"] == saved["id"]


def test_overdue_and_due_soon_keys_raise_health_alerts():
    headers = _headers()
    old = _save(headers, label="old")
    soon = _save(headers, label="soon")
    _save(headers, label="fresh")
    _backdate(old["id"], 120)
    _backdate(soon["id"], 85)

    health = client.get("/v1/vault/health", headers=headers)
    assert health.status_code == 200
    body = health.json()
    assert body["health"] == "attention"
    assert body["counts"]["overdue"] == 1
    assert body["counts"]["due_soon"] == 1
    assert body["counts"]["fresh"] == 1
    # Most urgent alert first, and no value anywhere in the payload.
    assert body["alerts"][0]["label"] == "old"
    assert body["alerts"][0]["alert_level"] == "high"
    assert REAL_LOOKING not in health.text

    overdue = client.get("/v1/vault/secrets?status_filter=overdue",
                         headers=headers).json()
    assert [row["label"] for row in overdue] == ["old"]
    assert client.get("/v1/vault/secrets?status_filter=bogus",
                      headers=headers).status_code == 422


def test_rotation_resets_age_and_revoked_is_not_alerted():
    headers = _headers()
    saved = _save(headers)
    _backdate(saved["id"], 200)
    rotated = client.post(f"/v1/vault/secrets/{saved['id']}/rotate",
                          json={"value": REAL_LOOKING + "ab"},
                          headers=headers)
    assert rotated.status_code == 200
    assert rotated.json()["rotation_status"] == "fresh"
    assert rotated.json()["days_since_rotation"] == 0
    assert rotated.json()["never_rotated"] is False

    _backdate(saved["id"], 200)
    revoked = client.post(f"/v1/vault/secrets/{saved['id']}/revoke",
                          headers=headers)
    assert revoked.json()["rotation_status"] == "revoked"
    health = client.get("/v1/vault/health", headers=headers).json()
    assert health["alerts"] == [] and health["health"] == "healthy"


def test_vault_health_and_secret_are_owner_scoped():
    owner = _headers()
    saved = _save(owner)
    _backdate(saved["id"], 200)
    stranger = _headers()
    assert client.get(f"/v1/vault/secrets/{saved['id']}",
                      headers=stranger).status_code == 404
    other_health = client.get("/v1/vault/health",
                              headers=stranger).json()
    assert other_health["counts"]["total"] == 0
    assert other_health["alerts"] == []
    assert client.get("/v1/vault/health").status_code == 401


def test_placeholder_value_warns_without_echoing_value():
    headers = _headers()
    saved = _save(headers, value="sk-test-placeholder-value-1234")
    codes = [warning["code"] for warning in saved["value_warnings"]]
    assert "looks_like_placeholder" in codes
    assert "sk-test-placeholder" not in str(saved)
    clean = assess_secret_value(REAL_LOOKING, "openai")
    assert clean["warnings"] == [] and clean["looks_usable"] is True
    spaced = assess_secret_value("sk-live has spaces inside it ok",
                                 "openai")
    assert spaced["looks_usable"] is False


def test_age_info_and_health_helpers_are_pure_metadata():
    now = datetime.now(timezone.utc)
    info = secret_age_info(created_at=now - timedelta(days=100), now=now)
    assert info["rotation_status"] == "overdue"
    assert info["days_until_rotation"] < 0
    summary = vault_health([{**info, "id": "1", "provider": "openai",
                             "label": "x", "is_active": True,
                             "encrypted_value": "must-not-copy"}])
    assert summary["counts"]["overdue"] == 1
    assert "must-not-copy" not in str(summary)
