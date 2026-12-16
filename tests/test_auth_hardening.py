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


# --- Token shape, throttle decision, recovery, password change ----------

import base64
import hashlib
import hmac
import json
import time

import pytest
from fastapi import HTTPException

from nova_api.db import SessionLocal
from nova_api.models import AccountToken, User
from nova_api.services.auth import (
    account_token_state,
    login_throttle_decision,
    normalize_email,
    read_access_token_claims,
    summarize_session_risks,
    verify_password,
    verify_password_with_timing_guard,
)


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _craft_token(payload, header=None):
    head = _b64(json.dumps(
        header or {"alg": "HS256", "typ": "JWT"}).encode())
    body = _b64(json.dumps(payload).encode())
    signature = _b64(hmac.new(
        settings.auth_secret.encode(), f"{head}.{body}".encode(),
        hashlib.sha256).digest())
    return f"{head}.{body}.{signature}"


def _claims(**overrides):
    now = int(time.time())
    claims = {"sub": "user-1", "jti": "a" * 32, "ver": 0,
              "iat": now, "exp": now + 3600}
    claims.update(overrides)
    return claims


def test_crafted_token_shapes_are_refused():
    assert read_access_token_claims(_craft_token(_claims()))["sub"] == "user-1"
    now = int(time.time())
    bad = [
        _craft_token(_claims(), {"alg": "none", "typ": "JWT"}),
        _craft_token(_claims(), {"alg": "HS256", "typ": "JWT", "kid": "x"}),
        _craft_token(_claims(exp=now - 1)),
        _craft_token(_claims(iat=now + 3600, exp=now + 7200)),
        _craft_token(_claims(exp=now + 31 * 24 * 3600)),
        _craft_token(_claims(exp=True)),
        _craft_token(_claims(ver=-1)),
        _craft_token(_claims(jti="not-hex")),
        _craft_token(_claims(sub="")),
        _craft_token(_claims(sub=123)),
        "x" * 5000,
        "only.two",
        "",
    ]
    for token in bad:
        with pytest.raises(HTTPException) as raised:
            read_access_token_claims(token)
        assert raised.value.status_code == 401, token[:40]
    # A flipped payload character breaks the signature.
    good = _craft_token(_claims())
    head, body, signature = good.split(".")
    flipped = body[:-1] + ("A" if body[-1] != "A" else "B")
    with pytest.raises(HTTPException):
        read_access_token_claims(f"{head}.{flipped}.{signature}")


def test_verify_password_rejects_malformed_stored_hashes():
    stored = hash_password("correct horse battery staple 9!")
    assert verify_password("correct horse battery staple 9!", stored)
    assert not verify_password("wrong", stored)
    assert not verify_password("x" * 2000, stored)
    for malformed in ("", "scrypt$only", "md5$aa$bb", "scrypt$!!$bb",
                      "scrypt$" + _b64(b"tiny") + "$" + _b64(b"x" * 64),
                      "scrypt$" + _b64(b"s" * 16) + "$" + _b64(b"x" * 10),
                      None, 42):
        assert verify_password("whatever", malformed) is False
    assert verify_password_with_timing_guard("whatever", None) is False
    assert verify_password_with_timing_guard(
        "correct horse battery staple 9!", stored) is True
    with pytest.raises(ValueError):
        hash_password("x" * 2000)


def test_login_throttle_decision_caps_and_backoff():
    open_decision = login_throttle_decision(
        account_failures=4, ip_failures=19, max_failures=5,
        lockout_minutes=15)
    assert open_decision["blocked"] is False
    assert open_decision["attempts_left"] == 1
    account = login_throttle_decision(
        account_failures=5, ip_failures=5, max_failures=5,
        lockout_minutes=15)
    assert account["blocked"] and account["reason"] == "account"
    assert account["retry_after_seconds"] == 15 * 60
    stuffed = login_throttle_decision(
        account_failures=0, ip_failures=20, max_failures=5,
        lockout_minutes=15)
    assert stuffed["blocked"] and stuffed["reason"] == "network"
    hammered = login_throttle_decision(
        account_failures=9, ip_failures=9, max_failures=5,
        lockout_minutes=15)
    assert hammered["retry_after_seconds"] > account["retry_after_seconds"]


def test_account_token_state_and_email_normalisation():
    now = datetime.now(timezone.utc)
    assert account_token_state(
        used_at=None, expires_at=now + timedelta(hours=1), now=now) == "usable"
    assert account_token_state(
        used_at=now, expires_at=now + timedelta(hours=1), now=now) == "used"
    assert account_token_state(
        used_at=now, expires_at=now - timedelta(hours=1), now=now) == "used"
    assert account_token_state(
        used_at=None, expires_at=now - timedelta(seconds=1),
        now=now) == "expired"
    assert normalize_email("  Owner@Example.COM ") == "owner@example.com"
    posture = summarize_session_risks([
        {"active": True, "level": "high", "score": 80},
        {"active": True, "level": "low", "score": 5},
        {"active": False, "level": "inactive", "score": 0},
    ])
    assert posture["posture"] == "attention"
    assert posture["worst_active_score"] == 80
    assert summarize_session_risks([])["posture"] == "healthy"


def test_change_password_revokes_everything_and_reissues():
    payload, first = _register()
    second = client.post("/v1/auth/login", json=payload).json()["access_token"]
    wrong = client.post("/v1/auth/change-password", headers=_headers(first),
                        json={"current_password": "nope-nope-nope-1!",
                              "new_password": "Brand-new-passphrase-2026!"})
    assert wrong.status_code == 401
    same = client.post("/v1/auth/change-password", headers=_headers(first),
                       json={"current_password": payload["password"],
                             "new_password": payload["password"]})
    assert same.status_code == 422
    weak = client.post("/v1/auth/change-password", headers=_headers(first),
                       json={"current_password": payload["password"],
                             "new_password": "password123456"})
    assert weak.status_code == 422
    changed = client.post(
        "/v1/auth/change-password", headers=_headers(first),
        json={"current_password": payload["password"],
              "new_password": "Brand-new-passphrase-2026!"})
    assert changed.status_code == 200, changed.text
    fresh = changed.json()["access_token"]
    assert client.get("/v1/tasks", headers=_headers(first)).status_code == 401
    assert client.get("/v1/tasks", headers=_headers(second)).status_code == 401
    assert client.get("/v1/tasks", headers=_headers(fresh)).status_code == 200
    assert client.post("/v1/auth/login", json=payload).status_code == 401
    relogin = client.post("/v1/auth/login", json={
        "email": payload["email"],
        "password": "Brand-new-passphrase-2026!"})
    assert relogin.status_code == 200
    # Another account is untouched by the change.
    _, stranger = _register()
    assert client.get("/v1/tasks", headers=_headers(stranger)).status_code == 200


def test_revoke_other_sessions_keeps_current_and_token_view_is_safe():
    payload, first = _register()
    second = client.post("/v1/auth/login", json=payload).json()["access_token"]
    described = client.get("/v1/auth/token", headers=_headers(first))
    assert described.status_code == 200
    assert first not in described.text
    assert described.json()["expires_in_seconds"] > 0
    assert len(described.json()["fingerprint_prefix"]) == 12
    revoked = client.post("/v1/auth/sessions/revoke-others",
                          headers=_headers(first))
    assert revoked.status_code == 200
    assert revoked.json()["revoked"] >= 1
    assert client.get("/v1/tasks", headers=_headers(first)).status_code == 200
    assert client.get("/v1/tasks", headers=_headers(second)).status_code == 401
    assert client.post("/v1/auth/sessions/revoke-others").status_code == 401


def test_password_reset_reuse_refused_and_link_survives():
    payload, token = _register()
    raw = "reset-token-value-for-test-123456"
    with SessionLocal() as db:
        user = db.query(User).filter_by(email=payload["email"]).one()
        db.add(AccountToken(
            user_id=user.id, purpose="password_reset",
            token_hash=hashlib.sha256(raw.encode()).hexdigest(),
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=30)))
        db.commit()
    reused = client.post("/v1/auth/password-reset/confirm", json={
        "token": raw, "new_password": payload["password"]})
    assert reused.status_code == 422
    confirmed = client.post("/v1/auth/password-reset/confirm", json={
        "token": raw, "new_password": "Recovered-passphrase-2026!"})
    assert confirmed.status_code == 204, confirmed.text
    # Replay of the same link and the old session both fail now.
    assert client.post("/v1/auth/password-reset/confirm", json={
        "token": raw, "new_password": "Another-passphrase-2026!"},
    ).status_code == 400
    assert client.get("/v1/tasks", headers=_headers(token)).status_code == 401


def test_password_reset_requests_are_throttled_but_generic():
    payload, token = _register()
    for _ in range(7):
        response = client.post("/v1/auth/password-reset/request",
                               json={"email": payload["email"]})
        assert response.status_code == 202
        assert "If an account exists" in response.json()["message"]
    unknown = client.post("/v1/auth/password-reset/request",
                          json={"email": f"{uuid4().hex}@example.com"})
    assert unknown.status_code == 202
    audit = client.get(
        "/v1/audit?prefix=account.password_reset_requested",
        headers=_headers(token)).json()
    assert len(audit) == 5  # capped, however many times asked


def test_security_summary_counts_failed_logins():
    payload, token = _register()
    for _ in range(3):
        assert client.post("/v1/auth/login", json={
            "email": payload["email"],
            "password": "wrong-password-2026!"}).status_code == 401
    summary = client.get("/v1/auth/security-summary",
                         headers=_headers(token)).json()
    assert summary["failed_logins_24h"] == 3
    assert summary["session_posture"]["active"] >= 1
    assert "recent_failed_logins" in [
        item["code"] for item in summary["recommendations"]]



def test_auth_schemas_canonicalise_and_validate():
    import pytest
    from pydantic import ValidationError

    from nova_api.schemas.auth import (
        ChangePasswordRequest,
        LoginRequest,
        PasswordBatchCheckRequest,
        PasswordResetConfirmBody,
        RegisterRequest,
        SessionSummary,
        delivery_status_label,
        security_score_band,
        session_state_label,
    )

    assert RegisterRequest(
        email="  User@Example.COM ",
        password="NOVA-test-password-2026!").email == "user@example.com"
    assert LoginRequest(email="USER@example.com",
                        password="x").email == "user@example.com"
    assert PasswordResetConfirmBody(
        token="  abcdefghijklmnop  ",
        new_password="NOVA-test-password-2026!").token == "abcdefghijklmnop"
    with pytest.raises(ValidationError):
        ChangePasswordRequest(current_password="same-password-2026!",
                              new_password="same-password-2026!")
    with pytest.raises(ValidationError):
        PasswordBatchCheckRequest(passwords=["x" * 300])
    from datetime import datetime, timezone
    from uuid import uuid4

    now = datetime.now(timezone.utc)
    session = SessionSummary(
        id=uuid4(), device="phone", created_at=now, expires_at=now,
        last_seen_at=now, active=True, current=True)
    assert session.state == "current"
    assert session_state_label(session.state, arabic=True) == "الجهاز ده"
    assert delivery_status_label("not_configured", arabic=True)
    assert [security_score_band(score) for score in (100, 70, 50, 10)] == [
        "strong", "good", "watch", "attention"]
    assert security_score_band("junk") == "unknown"


def test_password_batch_check_and_optional_auth_dependency():
    payload, token = _register()
    batch = client.post("/v1/auth/password-policy/check-batch", json={
        "passwords": ["password123", "NOVA-strong-passphrase-2026!"],
        "email": payload["email"]})
    assert batch.status_code == 200
    body = batch.json()
    assert body["valid_count"] == 1
    assert body["strongest_index"] == 1
    assert "NOVA-strong" not in batch.text  # candidates never echoed
    too_many = client.post("/v1/auth/password-policy/check-batch",
                           json={"passwords": ["x"] * 11})
    assert too_many.status_code == 422
    from fastapi.security import HTTPAuthorizationCredentials

    from nova_api.db import SessionLocal
    from nova_api.services.dependencies import auth_context, optional_current_user, session_counts

    with SessionLocal() as db:
        assert optional_current_user(None, db) is None
        garbage = HTTPAuthorizationCredentials(
            scheme="Bearer", credentials="garbage.token.here")
        assert optional_current_user(garbage, db) is None
        good = HTTPAuthorizationCredentials(
            scheme="Bearer", credentials=token)
        user = optional_current_user(good, db)
        assert user is not None and user.email == payload["email"]
        context = auth_context(user, good, db)
        public = context.public()
        assert public["has_device_session"] is True
        assert len(public["token_fingerprint_prefix"]) == 12
        assert token not in str(public)
        counts = session_counts(db, user)
        assert counts["active"] >= 1 and counts["total"] >= counts["active"]
