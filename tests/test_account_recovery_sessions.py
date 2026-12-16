"""Password reset, email verification, device sessions, memory in chat."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select

from nova_api.config import settings
from nova_api.db import SessionLocal, initialize_database
from nova_api.main import app
from nova_api.models import AccountToken, User
from nova_api.routes import auth as auth_routes

settings.auth_secret = "test-only-secret-that-is-long-enough-123456"
initialize_database()
client = TestClient(app)

PASSWORD = "NOVA-test-password-2026!"


def _register(password=PASSWORD):
    email = f"{uuid4().hex}@example.com"
    response = client.post(
        "/v1/auth/register",
        json={"email": email, "password": password},
        headers={"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0) Safari/604.1"},
    )
    assert response.status_code == 201, response.text
    return email, response.json()["access_token"]


def _headers(token):
    return {"Authorization": "Bearer " + token}


def _capture_delivery(monkeypatch):
    sent = {}

    def fake_deliver(to_email, purpose, raw_token):
        sent[purpose] = raw_token
        sent["to"] = to_email
        return "sent"

    monkeypatch.setattr(auth_routes, "deliver_account_token", fake_deliver)
    return sent


def test_password_reset_single_use_and_signs_out_sessions(monkeypatch):
    email, old_token = _register()
    sent = _capture_delivery(monkeypatch)
    requested = client.post("/v1/auth/password-reset/request", json={"email": email})
    assert requested.status_code == 202
    assert requested.json()["email_delivery"] == "sent"
    raw = sent["password_reset"]
    # Only the hash is stored.
    with SessionLocal() as db:
        row = db.scalar(select(AccountToken).where(AccountToken.purpose == "password_reset")
                        .order_by(AccountToken.created_at.desc()))
        assert raw not in row.token_hash and len(row.token_hash) == 64

    confirmed = client.post("/v1/auth/password-reset/confirm", json={
        "token": raw, "new_password": "NOVA-new-password-2026!",
    })
    assert confirmed.status_code == 204
    # Single use.
    assert client.post("/v1/auth/password-reset/confirm", json={
        "token": raw, "new_password": "NOVA-other-password-2026!",
    }).status_code == 400
    # Old session invalidated, old password dead, new password works.
    assert client.get("/v1/tasks", headers=_headers(old_token)).status_code == 401
    assert client.post("/v1/auth/login", json={
        "email": email, "password": PASSWORD,
    }).status_code == 401
    assert client.post("/v1/auth/login", json={
        "email": email, "password": "NOVA-new-password-2026!",
    }).status_code == 200


def test_password_reset_request_is_generic_and_honest_without_provider():
    response = client.post(
        "/v1/auth/password-reset/request",
        json={"email": f"{uuid4().hex}@example.com"},
    )
    assert response.status_code == 202
    assert "If an account exists" in response.json()["message"]
    assert response.json()["email_delivery"] in {"not_configured", "queued"}


def test_expired_reset_token_is_refused(monkeypatch):
    email, _ = _register()
    sent = _capture_delivery(monkeypatch)
    client.post("/v1/auth/password-reset/request", json={"email": email})
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.email == email))
        row = db.scalar(select(AccountToken).where(
            AccountToken.user_id == user.id,
            AccountToken.purpose == "password_reset",
            AccountToken.used_at.is_(None),
        ))
        row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        db.commit()
    assert client.post("/v1/auth/password-reset/confirm", json={
        "token": sent["password_reset"],
        "new_password": "NOVA-new-password-2026!",
    }).status_code == 400


def test_email_verification_flow(monkeypatch):
    _, token = _register()
    sent = _capture_delivery(monkeypatch)
    requested = client.post("/v1/auth/email-verify/request", headers=_headers(token))
    assert requested.status_code == 202
    assert requested.json()["email_delivery"] == "sent"
    confirmed = client.post("/v1/auth/email-verify/confirm",
                            json={"token": sent["email_verify"]})
    assert confirmed.status_code == 204
    sessions = client.get("/v1/auth/sessions", headers=_headers(token)).json()
    assert sessions["email_verified"] is True
    # Token cannot be reused.
    assert client.post("/v1/auth/email-verify/confirm",
                       json={"token": sent["email_verify"]}).status_code == 400


def test_sessions_list_and_revoke_specific_device():
    email, first = _register()
    second = client.post(
        "/v1/auth/login",
        json={"email": email, "password": PASSWORD},
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0) Chrome/126.0"},
    ).json()["access_token"]

    listed = client.get("/v1/auth/sessions", headers=_headers(second)).json()
    sessions = listed["sessions"]
    assert len(sessions) >= 2
    assert any(s["current"] for s in sessions)
    assert any("iPhone" in s["device"] for s in sessions)
    assert any("Windows" in s["device"] for s in sessions)

    first_session = next(s for s in sessions if not s["current"])
    assert client.delete(
        f"/v1/auth/sessions/{first_session['id']}", headers=_headers(second)
    ).status_code == 204
    # Revoked device token dies, current device keeps working.
    assert client.get("/v1/tasks", headers=_headers(first)).status_code == 401
    assert client.get("/v1/tasks", headers=_headers(second)).status_code == 200


def test_other_user_cannot_revoke_session():
    _, owner = _register()
    _, stranger = _register()
    session_id = client.get(
        "/v1/auth/sessions", headers=_headers(owner)
    ).json()["sessions"][0]["id"]
    assert client.delete(
        f"/v1/auth/sessions/{session_id}", headers=_headers(stranger)
    ).status_code == 404


def test_long_term_memory_is_injected_into_chat(monkeypatch):
    captured = {}

    async def fake_reply(messages, api_key=None, system_prompt=None):
        captured["system_prompt"] = system_prompt or ""
        captured["messages"] = messages
        return "noted"

    monkeypatch.setattr(settings, "ai_provider", "openai")
    monkeypatch.setattr("nova_api.routes.chat.generate_reply", fake_reply)
    _, token = _register()
    created = client.post("/v1/memory", headers=_headers(token), json={
        "title": "هدف صابر",
        "content": "صابر يبني NOVA EXECUTOR ويريد 100 ملف كحد أقصى",
        "tags": ["nova"],
        "importance": 5,
        "pinned": True,
    })
    assert created.status_code in {200, 201}, created.text
    response = client.post("/v1/chat", headers=_headers(token), json={
        "messages": [{"role": "user", "content": "ما هدف مشروع NOVA؟"}],
    })
    assert response.status_code == 200, response.text
    assert "هدف صابر" in captured["system_prompt"]
    assert "100 ملف" in captured["system_prompt"]
