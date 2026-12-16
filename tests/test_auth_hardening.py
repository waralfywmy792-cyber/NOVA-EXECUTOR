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


# --- Password policy, session risk, account isolation ---------------------

from datetime import datetime, timedelta, timezone

from nova_api.services.auth import (
    assess_session_risk,
    evaluate_password,
    hash_password,
    parse_user_agent,
    password_hash_needs_upgrade,
    password_policy,
)


def test_password_policy_accepts_strong_and_rejects_weak():
    strong = evaluate_password("correct horse battery staple 9!",
                               "owner@example.com")
    assert strong["valid"] is True and strong["score"] >= 50
    for weak in ("password123456", "qwerty12345678", "aaaaaaaaaaaa",
                 "Short1!", "12345678901234"):
        result = evaluate_password(weak, "owner@example.com")
        assert result["valid"] is False, weak
        assert result["issues"], weak
        # The candidate itself is never echoed back.
        assert weak not in str(result)


def test_password_policy_flags_email_name_and_common_core():
    result = evaluate_password("ownerX9!longpassphrase", "owner@example.com")
    assert result["valid"] is False
    assert "contains_email" in [i["code"] for i in result["issues"]]
    assert evaluate_password("Password!2026")["valid"] is False
    policy = password_policy()
    assert policy["min_length"] == 12 and policy["tip_ar"]


def test_password_check_endpoint_and_public_policy():
    policy = client.get("/v1/auth/password-policy")
    assert policy.status_code == 200
    assert policy.json()["min_character_classes"] == 3
    checked = client.post("/v1/auth/password-policy/check", json={
        "password": "Tr0ub4dor&3xtra-long", "email": "a@example.com",
    })
    assert checked.status_code == 200
    body = checked.json()
    assert body["valid"] is True and body["checks"]["min_length"] is True
    assert "Tr0ub4dor" not in checked.text


def test_register_rejects_weak_password_with_issues():
    response = client.post("/v1/auth/register", json={
        "email": f"{uuid4().hex}@example.com",
        "password": "password123456",
    })
    assert response.status_code == 422
    assert "common_password" in response.text


def test_parse_user_agent_labels_devices_and_bots():
    iphone = parse_user_agent(
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0) Safari/604.1")
    assert iphone["device"] == "iPhone" and iphone["is_mobile"] is True
    bot = parse_user_agent("curl/8.0")
    assert bot["is_bot"] is True
    assert parse_user_agent("")["label"] == "Unknown device"
    assert parse_user_agent(None)["browser"] == "Browser"


def test_session_risk_levels_and_reasons():
    now = datetime.now(timezone.utc)
    fresh = assess_session_risk(
        created_at=now, expires_at=now + timedelta(hours=1),
        last_seen_at=now, is_current=True, now=now)
    assert fresh["level"] == "low" and fresh["active"] is True
    stale = assess_session_risk(
        created_at=now - timedelta(days=40),
        expires_at=now + timedelta(hours=1),
        last_seen_at=now - timedelta(days=10),
        same_network_as_current=False, known_device=False,
        email_verified=False, now=now)
    assert stale["level"] == "high" and stale["score"] >= 45
    codes = [reason["code"] for reason in stale["reasons"]]
    assert "idle_over_week" in codes and "new_device" in codes
    revoked = assess_session_risk(
        created_at=now, expires_at=now + timedelta(hours=1),
        last_seen_at=now, revoked_at=now, now=now)
    assert revoked["level"] == "inactive" and revoked["active"] is False


def test_sessions_carry_risk_and_summary_is_owner_scoped():
    _, token = _register()
    listed = client.get("/v1/auth/sessions", headers=_headers(token))
    assert listed.status_code == 200
    body = listed.json()
    assert body["summary"]["active"] >= 1
    current = next(s for s in body["sessions"] if s["current"])
    assert current["risk"]["level"] in {"low", "medium", "high"}
    assert "current_device" in [r["code"] for r in current["risk"]["reasons"]]

    summary = client.get("/v1/auth/security-summary",
                         headers=_headers(token))
    assert summary.status_code == 200
    data = summary.json()
    assert data["active_sessions"] >= 1
    assert "***@" in data["email_masked"]
    assert data["recommendations"]
    # Another account sees only its own posture, never this user's.
    _, stranger = _register()
    other = client.get("/v1/auth/security-summary",
                       headers=_headers(stranger)).json()
    assert other["email_masked"] != data["email_masked"]
    assert client.get("/v1/auth/security-summary").status_code == 401


def test_password_hash_upgrade_detection():
    assert password_hash_needs_upgrade(hash_password("x" * 20)) is False
    assert password_hash_needs_upgrade("md5$deadbeef") is True
    assert password_hash_needs_upgrade("") is True
