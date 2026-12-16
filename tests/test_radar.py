"""Radar tests: training-lab data only, alerts and isolation verified."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from nova_api.config import settings
from nova_api.db import SessionLocal, initialize_database
from nova_api.main import app
from nova_api.models import Task, User
from nova_api.services import radar as svc

settings.auth_secret = "test-only-secret-that-is-long-enough-123456"
initialize_database()
client = TestClient(app)


def _register():
    response = client.post("/v1/auth/register", json={
        "email": f"{uuid4().hex}@example.com",
        "password": "NOVA-test-password-2026!",
    })
    assert response.status_code == 201
    return response.json()["access_token"]


def _headers(token=None):
    return {"Authorization": "Bearer " + (token or _register())}


def _user_id(token):
    me = client.get("/v1/auth/account", headers=_headers(token))
    if me.status_code == 200:
        return me.json()["user_id"]
    # Fall back: decode is unnecessary; sessions endpoint proves auth.
    raise AssertionError(f"cannot resolve user id: {me.status_code}")


def _seed_tasks(user_id, queued=0, failed=0, stale=0, old_minutes=0):
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        for i in range(queued):
            db.add(Task(user_id=user_id, instruction=f"مهمة تدريبية {i}",
                        status="queued",
                        created_at=now - timedelta(minutes=old_minutes)))
        for i in range(failed):
            db.add(Task(user_id=user_id, instruction=f"فشل تدريبي {i}",
                        status="failed", created_at=now))
        for i in range(stale):
            db.add(Task(user_id=user_id, instruction=f"عالقة تدريبية {i}",
                        status="running",
                        created_at=now - timedelta(hours=3),
                        started_at=now - timedelta(hours=3)))
        db.commit()


def test_threshold_validation():
    merged = svc.validate_thresholds({"queue_warn": 2})
    assert merged["queue_warn"] == 2
    assert merged["queue_critical"] == svc.DEFAULT_THRESHOLDS["queue_critical"]
    with pytest.raises(svc.RadarThresholdError):
        svc.validate_thresholds({"nope": 1})
    with pytest.raises(svc.RadarThresholdError):
        svc.validate_thresholds({"queue_warn": 99, "queue_critical": 3})
    with pytest.raises(svc.RadarThresholdError):
        svc.validate_thresholds({"error_rate_warn_percent": 101})
    with pytest.raises(svc.RadarThresholdError):
        svc.validate_thresholds({"notify_on_alert": "yes"})


def test_evaluate_alert_levels():
    snap = {
        "database": {"status": "connected", "latency_ms": 5},
        "queue": {"queued": 99, "oldest_queued_age_minutes": 45},
        "tasks": {"failed_last_24h": 4, "stale_running": 1},
        "server": {"error_rate_percent": 0},
        "approvals": {"pending": 0},
        "notifications": {"unread": 0},
    }
    alerts = svc.evaluate(snap, svc.DEFAULT_THRESHOLDS)
    by_code = {a["code"]: a["severity"] for a in alerts}
    assert by_code["queue_size"] == "critical"
    assert by_code["oldest_queued"] == "warning"
    assert by_code["failed_24h"] == "warning"
    assert by_code["stale_running"] == "warning"
    assert alerts[0]["severity"] == "critical"
    health = svc.health(snap, alerts)
    assert health["status"] == "critical" and health["score"] < 100


def test_status_requires_auth_and_is_healthy_when_empty():
    assert client.get("/v1/radar/status").status_code == 401
    result = client.get("/v1/radar/status", headers=_headers())
    assert result.status_code == 200
    body = result.json()
    assert body["snapshot"]["database"]["status"] == "connected"
    assert body["snapshot"]["queue"]["queued"] == 0
    assert body["health"]["status"] in ("healthy", "warning")
    # Read-only status records no events.
    events = client.get("/v1/radar/events", headers=_headers())
    assert events.json()["events"] == []


def test_scan_records_events_and_acknowledge():
    token = _register()
    headers = _headers(token)
    user_id = _user_id(token)
    _seed_tasks(user_id, queued=3, failed=2, old_minutes=90)
    put = client.put("/v1/radar/thresholds", headers=headers, json={
        "thresholds": {"queue_warn": 2, "queue_critical": 5,
                       "failed_24h_warn": 1, "failed_24h_critical": 4,
                       "oldest_queued_warn_minutes": 30,
                       "oldest_queued_critical_minutes": 120}})
    assert put.status_code == 200
    scan = client.post("/v1/radar/scan", headers=headers)
    assert scan.status_code == 200
    codes = {a["code"] for a in scan.json()["alerts"]}
    assert {"queue_size", "failed_24h", "oldest_queued"} <= codes
    assert "مهمة تدريبية" not in scan.text
    events = client.get("/v1/radar/events", headers=headers).json()["events"]
    assert len(events) >= 3
    ack = client.post(f"/v1/radar/events/{events[0]['id']}/ack",
                      headers=headers)
    assert ack.status_code == 200
    assert ack.json()["event"]["acknowledged_at"]
    remaining = client.get(
        "/v1/radar/events?unacknowledged_only=true",
        headers=headers).json()["events"]
    assert all(e["id"] != events[0]["id"] for e in remaining)


def test_thresholds_reject_bad_values_via_api():
    headers = _headers()
    bad = client.put("/v1/radar/thresholds", headers=headers,
                     json={"thresholds": {"queue_warn": -1}})
    assert bad.status_code == 422


def test_radar_isolation_between_users():
    token_a, token_b = _register(), _register()
    _seed_tasks(_user_id(token_a), queued=4)
    status_b = client.get("/v1/radar/status", headers=_headers(token_b))
    assert status_b.json()["snapshot"]["queue"]["queued"] == 0
    client.post("/v1/radar/scan", headers=_headers(token_a))
    events_b = client.get("/v1/radar/events", headers=_headers(token_b))
    assert events_b.json()["events"] == []
    event_a = client.get("/v1/radar/events",
                         headers=_headers(token_a)).json()["events"]
    if event_a:
        stolen = client.post(
            f"/v1/radar/events/{event_a[0]['id']}/ack",
            headers=_headers(token_b))
        assert stolen.status_code == 404


def test_stale_running_detected():
    token = _register()
    _seed_tasks(_user_id(token), stale=1)
    body = client.get("/v1/radar/status", headers=_headers(token)).json()
    assert body["snapshot"]["tasks"]["stale_running"] == 1
    assert any(a["code"] == "stale_running" for a in body["alerts"])
