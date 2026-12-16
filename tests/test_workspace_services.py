"""Notifications, preferences, metrics and data portability."""
from uuid import uuid4

from fastapi.testclient import TestClient

from nova_api.config import settings
from nova_api.db import initialize_database
from nova_api.main import app

settings.auth_secret = "test-only-secret-that-is-long-enough-123456"
initialize_database()
client = TestClient(app)


def _headers():
    response = client.post("/v1/auth/register", json={
        "email": f"{uuid4().hex}@example.com",
        "password": "NOVA-test-password-2026!",
    })
    assert response.status_code == 201
    return {"Authorization": "Bearer " + response.json()["access_token"]}


def test_preferences_defaults_update_and_validation():
    headers = _headers()
    defaults = client.get("/v1/preferences", headers=headers).json()["preferences"]
    assert defaults["language"] == "ar"
    assert defaults["timezone"] == "Europe/Rome"

    updated = client.put("/v1/preferences", json={"values": {
        "language": "it", "theme": "light", "default_agent": "coder",
    }}, headers=headers)
    assert updated.status_code == 200
    assert updated.json()["preferences"]["language"] == "it"

    bad = client.put("/v1/preferences", json={"values": {"language": "xx"}},
                     headers=headers)
    assert bad.status_code == 422
    bad_tz = client.put("/v1/preferences",
                        json={"values": {"timezone": "Nowhere/Nope"}},
                        headers=headers)
    assert bad_tz.status_code == 422


def test_notifications_flow_and_isolation():
    headers = _headers()
    client.put("/v1/preferences", json={"values": {"theme": "dark"}},
               headers=headers)
    listed = client.get("/v1/notifications", headers=headers).json()
    assert listed["unread_count"] >= 1
    note_id = listed["notifications"][0]["id"]

    stranger = _headers()
    assert client.post(f"/v1/notifications/{note_id}/read",
                       headers=stranger).status_code == 404

    read = client.post(f"/v1/notifications/{note_id}/read", headers=headers)
    assert read.json()["is_read"] is True
    assert client.post("/v1/notifications/read-all",
                       headers=headers).status_code == 200
    after = client.get("/v1/notifications?unread_only=true",
                       headers=headers).json()
    assert after["unread_count"] == 0


def test_export_import_round_trip_without_secrets():
    headers = _headers()
    client.post("/v1/memory", json={
        "title": "هدف صابر", "content": "100 ملف و40 ألف سطر", "tags": ["nova"],
    }, headers=headers)
    exported = client.get("/v1/data/export", headers=headers).json()
    assert exported["export_version"] == 1
    assert any(m["title"] == "هدف صابر" for m in exported["memories"])
    assert "password" not in str(exported).lower()
    assert "encrypted_value" not in str(exported)

    other = _headers()
    imported = client.post("/v1/data/import", json=exported, headers=other)
    assert imported.status_code == 200
    assert imported.json()["memories_added"] >= 1
    again = client.post("/v1/data/import", json=exported, headers=other).json()
    assert again["memories_added"] == 0  # duplicates skipped


def test_metrics_requires_auth_and_reports_workspace():
    assert client.get("/v1/metrics").status_code == 401
    headers = _headers()
    data = client.get("/v1/metrics", headers=headers).json()
    assert data["database"] == "connected"
    assert data["runtime"]["total_requests"] > 0
    assert "tasks" in data["workspace"]
    assert "unread_notifications" in data["workspace"]
