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


# --- Weak reset choices, email templates, delivery payload -----------------

from nova_api.services import email as email_service


def test_weak_new_password_does_not_burn_reset_token(monkeypatch):
    email, _ = _register()
    sent = _capture_delivery(monkeypatch)
    client.post("/v1/auth/password-reset/request", json={"email": email})
    weak = client.post("/v1/auth/password-reset/confirm", json={
        "token": sent["password_reset"], "new_password": "password123456",
    })
    assert weak.status_code == 422
    # The same link still works with a strong password.
    strong = client.post("/v1/auth/password-reset/confirm", json={
        "token": sent["password_reset"],
        "new_password": "NOVA-stronger-password-2026!",
    })
    assert strong.status_code == 204
    assert client.post("/v1/auth/login", json={
        "email": email, "password": "NOVA-stronger-password-2026!",
    }).status_code == 200


def test_account_email_templates_are_bilingual_and_escaped():
    link = "https://example.com/?reset_token=abc&next=<script>"
    rendered = email_service.render_account_email("password_reset", link)
    assert "Reset your NOVA EXECUTOR password" in rendered["subject"]
    assert "إعادة تعيين" in rendered["text"]
    assert "works once" in rendered["text"]
    assert "<script>" not in rendered["html"]
    assert "&lt;script&gt;" in rendered["html"]
    verify = email_service.render_account_email(
        "email_verify", "https://example.com/?verify_token=xyz")
    assert "أكّد عنوان البريد" in verify["text"]
    try:
        email_service.render_account_email("unknown", link)
        raise AssertionError("unknown purpose must raise")
    except ValueError:
        pass


def test_security_notice_templates_carry_no_token():
    notice = email_service.render_security_notice(
        "vault_rotation_reminder", "Label: <b>default</b>")
    assert "rotation" in notice["subject"]
    assert "تدوير" in notice["text"]
    assert "<b>default</b>" not in notice["html"]
    assert "token" not in notice["text"].casefold()
    changed = email_service.render_security_notice("password_changed")
    assert "signed out" in changed["text"]


def test_mask_email_hides_local_part():
    assert email_service.mask_email("sabir@example.com") == \
        "sa***@example.com"
    assert email_service.mask_email("a@example.com") == "a***@example.com"
    assert email_service.mask_email("not-an-email") == "***"
    assert email_service.mask_email("") == "***"


def test_delivery_sends_text_and_html_via_provider(monkeypatch):
    captured = {}

    class FakeResponse:
        def raise_for_status(self):
            return None

    def fake_post(url, headers=None, json=None, timeout=None):
        captured.update(url=url, headers=headers, json=json)
        return FakeResponse()

    monkeypatch.setattr(email_service.httpx, "post", fake_post)
    monkeypatch.setattr(settings, "email_provider", "resend")
    monkeypatch.setattr(settings, "email_api_key", "test-provider-key")
    monkeypatch.setattr(settings, "email_from", "NOVA <no-reply@example.com>")
    try:
        status_text = email_service.deliver_account_token(
            "owner@example.com", "password_reset", "raw-token-value")
        assert status_text == "sent"
        payload = captured["json"]
        assert payload["to"] == ["owner@example.com"]
        assert "raw-token-value" in payload["text"]
        assert "raw-token-value" in payload["html"]
        assert payload["subject"].startswith("Reset your")
        # The provider key travels in the header only, never the body.
        assert "test-provider-key" not in str(payload)
        notice = email_service.deliver_security_notice(
            "owner@example.com", "new_device_login")
        assert notice == "sent"
        assert "raw-token-value" not in str(captured["json"])
    finally:
        monkeypatch.setattr(settings, "email_provider", "none")
        monkeypatch.setattr(settings, "email_api_key", None)


def test_delivery_rejects_bad_recipient_before_provider(monkeypatch):
    monkeypatch.setattr(settings, "email_provider", "resend")
    monkeypatch.setattr(settings, "email_api_key", "test-provider-key")
    monkeypatch.setattr(settings, "email_from", "NOVA <no-reply@example.com>")
    try:
        try:
            email_service.deliver_account_token(
                "not-an-email", "email_verify", "raw")
            raise AssertionError("bad recipient must raise")
        except email_service.EmailDeliveryError:
            pass
    finally:
        monkeypatch.setattr(settings, "email_provider", "none")
        monkeypatch.setattr(settings, "email_api_key", None)


def test_sessions_of_other_user_are_never_listed():
    _, owner = _register()
    _, stranger = _register()
    owner_ids = {s["id"] for s in client.get(
        "/v1/auth/sessions", headers=_headers(owner)).json()["sessions"]}
    stranger_ids = {s["id"] for s in client.get(
        "/v1/auth/sessions", headers=_headers(stranger)).json()["sessions"]}
    assert owner_ids and stranger_ids
    assert owner_ids.isdisjoint(stranger_ids)



def test_email_catalog_preview_and_recipient_validation():
    from nova_api.services import email as email_service

    catalog = email_service.email_template_catalog()
    purposes = {row["purpose"] for row in catalog["security_notices"]}
    assert {"sessions_revoked", "vault_secret_revoked",
            "approval_requested"} <= purposes
    assert all(row["contains_token"] is False
               for row in catalog["security_notices"])
    preview = email_service.preview_account_email(
        "password_reset", "sabir@example.com")
    assert preview["to_masked"] == "sa***@example.com"
    assert preview["contains_real_token"] is False
    assert "REDACTED" not in preview["subject"]
    good = email_service.validate_recipient_address(" User+tag@Example.COM ")
    assert good["valid"] is True
    assert good["normalized"] == "user+tag@example.com"
    assert {row["code"] for row in good["warnings"]} == {"plus_address"}
    disposable = email_service.validate_recipient_address(
        "admin@mailinator.com")
    assert disposable["valid"] is True
    assert {row["code"] for row in disposable["warnings"]} == {
        "disposable_domain", "role_address"}
    for bad in ("", "no-at.example.com", "a@@example.com",
                ".a@example.com", "a@example", "a b@example.com"):
        assert email_service.validate_recipient_address(bad)["valid"] is False
    assert email_service.classify_provider_status(429) == {
        "category": "rate_limited", "retryable": True, "status_code": 429}
    assert email_service.classify_provider_status(422)["retryable"] is False
    assert email_service.classify_provider_status(503)["retryable"] is True
    assert email_service.delivery_outcome_label(
        "not_configured")["label_ar"]


def test_account_profile_and_revoke_stale_sessions_isolated():
    from nova_api.models import UserSession

    email, token = _register()
    profile = client.get("/v1/auth/account", headers=_headers(token))
    assert profile.status_code == 200
    body = profile.json()
    assert body["email"] == email
    assert body["email_masked"].endswith("@example.com")
    assert body["active_sessions"] >= 1
    assert client.get("/v1/auth/account").status_code == 401
    # Age a second session past the idle cutoff; current stays signed in.
    second = client.post("/v1/auth/login", json={
        "email": email, "password": PASSWORD}).json()["access_token"]
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.email == email))
        rows = db.scalars(select(UserSession).where(
            UserSession.user_id == user.id)).all()
        assert len(rows) >= 2
        for row in rows:
            row.last_seen_at = datetime.now(timezone.utc) - timedelta(days=90)
        db.commit()
    revoked = client.post(
        "/v1/auth/sessions/revoke-stale", headers=_headers(token),
        json={"idle_days": 30, "keep_current": True})
    assert revoked.status_code == 200
    assert revoked.json()["revoked"] >= 1
    assert revoked.json()["current_session_kept"] is True
    assert client.get("/v1/auth/account",
                      headers=_headers(token)).status_code == 200
    assert client.get("/v1/auth/account",
                      headers=_headers(second)).status_code == 401
    bad = client.post("/v1/auth/sessions/revoke-stale",
                      headers=_headers(token), json={"idle_days": 0})
    assert bad.status_code == 422
