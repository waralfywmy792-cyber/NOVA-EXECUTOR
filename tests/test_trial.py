"""Trial tests: countdown, automatic lock, limits, activation.

Training-lab data only, with simulated clocks for expiry -- no test
waits ten real minutes.
"""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from vax_api.config import settings
from vax_api.db import SessionLocal, initialize_database
from vax_api.main import app
from vax_api.models import Notification, User
from vax_api.services import trial as svc

settings.auth_secret = "test-only-secret-that-is-long-enough-123456"
initialize_database()
client = TestClient(app)
T0 = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)


def _account():
    email = f"{uuid4().hex}@example.com"
    response = client.post("/v1/auth/register", json={
        "email": email,
        "password": "VAX-test-password-2026!",
    })
    assert response.status_code == 201
    headers = {"Authorization": "Bearer " + response.json()["access_token"]}
    with SessionLocal() as db:
        user_id = db.scalar(select(User.id).where(
            User.email == email))
    return headers, user_id


def _user(db, user_id):
    return db.get(User, user_id)


def test_default_trial_is_ten_minutes_with_countdown():
    headers, _ = _account()
    started = client.post("/v1/trial/start", json={}, headers=headers)
    assert started.status_code == 201
    data = started.json()
    assert data["duration_seconds"] == 600
    assert data["status"] == "active"
    assert 590 <= data["remaining_seconds"] <= 600
    assert data["countdown"].startswith("09:") or \
        data["countdown"] == "10:00"
    again = client.post("/v1/trial/start", json={}, headers=headers)
    assert again.status_code == 422


def test_simulated_clock_warns_then_locks_automatically():
    headers, user_id = _account()
    with SessionLocal() as db:
        user = _user(db, user_id)
        view = svc.start(db, user, duration_seconds=600, now=T0)
        assert view["countdown"] == "10:00"
        near = svc.status(db, user, now=T0 + timedelta(seconds=500))
        assert near["remaining_seconds"] == 100
        assert near["status"] == "active"
        locked = svc.status(db, user, now=T0 + timedelta(seconds=601))
        assert locked["status"] == "locked"
        assert locked["is_locked"] is True
        assert locked["remaining_seconds"] == 0
        notes = db.scalars(select(Notification).where(
            Notification.user_id == user.id)).all()
        titles = [note.title for note in notes]
        assert "التجربة قربت تخلص" in titles
        assert "انتهت التجربة واتقفلت" in titles
        with pytest.raises(svc.TrialError):
            svc.use_action(db, user, "chat",
                           now=T0 + timedelta(seconds=602))
        gate = svc.check_access(db, user, now=T0 + timedelta(seconds=602))
        assert gate["allowed"] is False
        assert gate["reason"] == "locked"


def test_action_limit_during_trial():
    headers, user_id = _account()
    with SessionLocal() as db:
        user = _user(db, user_id)
        svc.start(db, user, duration_seconds=600, now=T0)
        trial = svc._latest(db, user)
        trial.actions_limit = 2
        db.commit()
        assert svc.use_action(db, user, "a", now=T0)["actions_left"] == 1
        assert svc.use_action(db, user, "b", now=T0)["actions_left"] == 0
        with pytest.raises(svc.TrialError):
            svc.use_action(db, user, "c", now=T0)


def test_activation_code_is_one_time_and_never_stored_plain():
    headers, user_id = _account()
    client.post("/v1/trial/start", json={"duration_seconds": 60},
                headers=headers)
    issued = client.post("/v1/trial/activation-code", json={},
                         headers=headers)
    assert issued.status_code == 201
    code = issued.json()["code"]
    wrong = client.post("/v1/trial/activate",
                        json={"code": "VAX-0000-0000-0000"},
                        headers=headers)
    assert wrong.status_code == 422
    done = client.post("/v1/trial/activate", json={"code": code},
                       headers=headers)
    assert done.status_code == 200
    assert done.json()["status"] == "activated"
    assert code not in done.text
    reuse = client.post("/v1/trial/activate", json={"code": code},
                        headers=headers)
    assert reuse.status_code == 422
    check = client.get("/v1/trial/check", headers=headers)
    assert check.json()["allowed"] is True


def test_activation_by_verified_account_state():
    headers, user_id = _account()
    refused = client.post("/v1/trial/activate-verified", json={},
                          headers=headers)
    assert refused.status_code == 422
    with SessionLocal() as db:
        user = _user(db, user_id)
        user.email_verified = True
        db.commit()
    done = client.post("/v1/trial/activate-verified", json={},
                       headers=headers)
    assert done.status_code == 200
    assert done.json()["activation_method"] == "verified_account"


def test_trial_is_isolated_between_users():
    first, _ = _account()
    second, _ = _account()
    client.post("/v1/trial/start", json={"duration_seconds": 60},
                headers=first)
    other = client.get("/v1/trial/status", headers=second)
    assert other.json()["status"] == "none"
    history = client.get("/v1/trial/history", headers=second)
    assert history.json()["count"] == 0


def test_short_trial_locks_over_http():
    headers, _ = _account()
    started = client.post("/v1/trial/start",
                          json={"duration_seconds": 1}, headers=headers)
    assert started.status_code == 201
    import time
    time.sleep(1.2)
    status = client.get("/v1/trial/status", headers=headers)
    assert status.json()["status"] == "locked"
    use = client.post("/v1/trial/use", json={"action": "chat"},
                      headers=headers)
    assert use.status_code == 403


def test_trial_requires_login_and_homepage_is_chat():
    # Trial stays an API system; the homepage is now one chat screen
    # with no system tabs, so no trial countdown lives in the page.
    assert client.get("/v1/trial/status").status_code in {401, 403}
    home = client.get("/")
    assert home.status_code == 200
    assert 'id="chat-input"' in home.text
    assert "trial-countdown" not in home.text
