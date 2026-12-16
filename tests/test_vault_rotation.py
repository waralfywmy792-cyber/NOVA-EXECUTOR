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


# --- Duplicate/same-value guards, verify, plan, label hygiene -----------

import pytest

import nova_api.routes.vault as vault_routes
from nova_api.services.vault import (
    decrypt_secret,
    encrypt_secret,
    normalize_secret_label,
    rotation_plan,
    secret_values_match,
    vault_key_fingerprint,
)

OTHER_VALUE = "sk-live-9f8e7d6c5b4a3210fedcba987654"


def test_same_value_cannot_stub_a_rotation():
    headers = _headers()
    saved = _save(headers)
    again = client.post("/v1/vault/secrets", headers=headers, json={
        "provider": "openai", "label": "default", "value": REAL_LOOKING})
    assert again.status_code == 409
    rotated = client.post(f"/v1/vault/secrets/{saved['id']}/rotate",
                          headers=headers, json={"value": REAL_LOOKING})
    assert rotated.status_code == 409
    # The stored key is untouched and still fresh from the first save.
    fetched = client.get(f"/v1/vault/secrets/{saved['id']}",
                         headers=headers).json()
    assert fetched["never_rotated"] is True


def test_duplicate_value_under_another_label_warns():
    headers = _headers()
    _save(headers, label="first")
    second = _save(headers, label="second")
    codes = [warning["code"] for warning in second["value_warnings"]]
    assert "duplicate_value" in codes
    assert REAL_LOOKING not in str(second)
    # A different user storing the same value gets no warning: the
    # comparison never crosses accounts.
    stranger = _headers()
    other = _save(stranger, label="first")
    assert "duplicate_value" not in [
        warning["code"] for warning in other["value_warnings"]]


def test_label_normalisation_and_case_insensitive_reuse():
    headers = _headers()
    saved = _save(headers, label="  My   Key ")
    assert saved["label"] == "My Key"
    replaced = client.post("/v1/vault/secrets", headers=headers, json={
        "provider": "openai", "label": "my key", "value": OTHER_VALUE})
    assert replaced.status_code == 201
    assert replaced.json()["id"] == saved["id"]
    assert len(client.get("/v1/vault/secrets", headers=headers).json()) == 1
    assert normalize_secret_label("  a\t b ") == "a b"
    for bad in ("", "   ", "x" * 81, "bad\x01label", None):
        with pytest.raises(ValueError):
            normalize_secret_label(bad)


def test_unusable_material_is_refused_and_foreign_prefix_warns():
    headers = _headers()
    private = client.post("/v1/vault/secrets", headers=headers, json={
        "provider": "openai", "label": "pem",
        "value": "-----BEGIN PRIVATE KEY----- abcdefghij"})
    assert private.status_code == 422
    newline = client.post("/v1/vault/secrets", headers=headers, json={
        "provider": "openai", "label": "nl",
        "value": "sk-live-abcdefghij\nInjected: header"})
    assert newline.status_code == 422
    foreign = _save(headers, value="ghp_1234567890abcdefghijklmnopqrstuv",
                    label="github-ish")
    assert "foreign_provider_prefix" in [
        warning["code"] for warning in foreign["value_warnings"]]
    jwt = assess_secret_value("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.signaturepart",
                              "openai")
    assert "looks_like_jwt" in [w["code"] for w in jwt["warnings"]]


def test_verify_endpoint_and_rotation_plan_are_owner_scoped():
    headers = _headers()
    old = _save(headers, label="old")
    soon = _save(headers, value=OTHER_VALUE, label="soon")
    _backdate(old["id"], 120)
    _backdate(soon["id"], 85)
    verified = client.post(f"/v1/vault/secrets/{old['id']}/verify",
                           headers=headers)
    assert verified.status_code == 200
    assert verified.json()["decryptable"] is True
    assert REAL_LOOKING not in verified.text
    plan = client.get("/v1/vault/rotation-plan", headers=headers)
    assert plan.status_code == 200
    body = plan.json()
    assert [a["label"] for a in body["actions"]] == ["old", "soon"]
    assert body["actions"][0]["action"] == "rotate_now"
    assert body["counts"] == {"rotate_now": 1, "rotate_soon": 1,
                              "no_action": 0}
    stranger = _headers()
    assert client.post(f"/v1/vault/secrets/{old['id']}/verify",
                       headers=stranger).status_code == 404
    assert client.get("/v1/vault/rotation-plan",
                      headers=stranger).json()["actions"] == []
    assert client.get("/v1/vault/rotation-plan").status_code == 401


def test_health_reports_key_fingerprint_not_key():
    headers = _headers()
    _save(headers)
    health = client.get("/v1/vault/health", headers=headers).json()
    assert health["vault_configured"] is True
    assert health["vault_key_fingerprint"] == vault_key_fingerprint()
    assert len(health["vault_key_fingerprint"]) == 12
    assert settings.vault_encryption_key not in str(health)


def test_revoke_is_idempotent_and_reactivation_is_explicit():
    headers = _headers()
    saved = _save(headers)
    first = client.post(f"/v1/vault/secrets/{saved['id']}/revoke",
                        headers=headers).json()
    assert first["already_revoked"] is False
    second = client.post(f"/v1/vault/secrets/{saved['id']}/revoke",
                         headers=headers).json()
    assert second["already_revoked"] is True
    assert second["revoked_at"] == first["revoked_at"]
    refused = client.post(f"/v1/vault/secrets/{saved['id']}/rotate",
                          headers=headers, json={"value": OTHER_VALUE})
    assert refused.status_code == 409
    revived = client.post(f"/v1/vault/secrets/{saved['id']}/rotate",
                          headers=headers,
                          json={"value": OTHER_VALUE, "reactivate": True})
    assert revived.status_code == 200
    assert revived.json()["is_active"] is True


def test_vault_cap_and_list_filters(monkeypatch):
    monkeypatch.setattr(vault_routes, "MAX_SECRETS_PER_USER", 2)
    headers = _headers()
    _save(headers, label="one")
    _save(headers, value=OTHER_VALUE, label="two")
    third = client.post("/v1/vault/secrets", headers=headers, json={
        "provider": "openai", "label": "three",
        "value": "sk-live-0123456789abcdef0123456789"})
    assert third.status_code == 409
    listed = client.get("/v1/vault/secrets?provider=openai&limit=1",
                        headers=headers).json()
    assert len(listed) == 1
    assert client.get("/v1/vault/secrets?provider=other",
                      headers=headers).json() == []


def test_encrypt_decrypt_guards_and_value_matching():
    token = encrypt_secret(REAL_LOOKING)
    assert decrypt_secret(token) == REAL_LOOKING
    assert secret_values_match(REAL_LOOKING, REAL_LOOKING)
    assert not secret_values_match(REAL_LOOKING, OTHER_VALUE)
    for bad in ("", None, "x" * 5000, "has\nnewline"):
        with pytest.raises(ValueError):
            encrypt_secret(bad)
    for bad in ("", None, "not-a-fernet-token", "x" * 20000, "é" * 40):
        with pytest.raises(ValueError):
            decrypt_secret(bad)
    plan = rotation_plan([
        {"id": "1", "label": "a", "rotation_status": "fresh"},
        {"id": "2", "label": "b", "rotation_status": "revoked"},
    ])
    assert plan["actions"] == [] and plan["counts"]["no_action"] == 2



def test_vault_export_providers_audit_and_bulk_revoke_isolated():
    owner = _headers()
    stranger = _headers()
    ids = []
    for label, value in (
            ("main", "sk-test-main-value-1234567890"),
            ("backup", "sk-test-backup-value-123456789")):
        saved = client.post("/v1/vault/secrets", headers=owner, json={
            "provider": "openai", "label": label, "value": value})
        assert saved.status_code == 201, saved.text
        ids.append(saved.json()["id"])
    exported = client.get("/v1/vault/export", headers=owner)
    assert exported.status_code == 200
    assert exported.json()["count"] == 2
    assert exported.json()["contains_secret_values"] is False
    assert "sk-test" not in exported.text
    assert client.get("/v1/vault/export",
                      headers=stranger).json()["count"] == 0
    providers = client.get("/v1/vault/providers", headers=owner).json()
    assert providers["total"] == 2
    assert providers["providers"][0]["labels"] == ["backup", "main"]
    assert providers["remaining_slots"] == providers[
        "max_secrets_per_user"] - 2
    audit = client.get("/v1/vault/audit", headers=owner).json()
    assert audit["by_event_type"].get("vault.secret.saved") == 2
    assert "sk-test" not in str(audit)
    assert client.get("/v1/vault/audit",
                      headers=stranger).json()["count"] == 0
    # A stranger cannot revoke the owner's keys, even knowing the ids.
    foreign = client.post("/v1/vault/secrets/bulk-revoke",
                          headers=stranger, json={"secret_ids": ids})
    assert foreign.json()["revoked_count"] == 0
    assert {row["reason"] for row in foreign.json()["skipped"]} == {
        "not_found"}
    bulk = client.post("/v1/vault/secrets/bulk-revoke", headers=owner,
                       json={"secret_ids": [ids[0], ids[0], "missing"]})
    assert bulk.json()["revoked"] == [ids[0]]
    assert {row["reason"] for row in bulk.json()["skipped"]} == {
        "duplicate", "not_found"}
    again = client.post("/v1/vault/secrets/bulk-revoke", headers=owner,
                        json={"secret_ids": [ids[0]]})
    assert again.json()["skipped"][0]["reason"] == "already_revoked"
    assert client.get("/v1/vault/export").status_code == 401
