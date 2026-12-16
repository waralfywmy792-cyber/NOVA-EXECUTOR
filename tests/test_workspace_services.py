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


def test_notification_filter_stats_and_bulk_cleanup():
    headers = _headers()
    client.put("/v1/preferences", json={"values": {"theme": "light"}},
               headers=headers)
    client.put("/v1/preferences", json={"values": {"theme": "dark"}},
               headers=headers)
    stats = client.get("/v1/notifications/stats", headers=headers).json()
    assert stats["total"] >= 2
    assert stats["by_kind"]["system"] >= 2
    assert stats["unread"] >= 2

    filtered = client.get("/v1/notifications?kind=system&q=Settings",
                          headers=headers).json()
    assert filtered["total"] >= 2
    assert all(n["kind"] == "system" for n in filtered["notifications"])

    page = client.get("/v1/notifications?limit=1&offset=1",
                      headers=headers).json()
    assert len(page["notifications"]) == 1
    assert page["offset"] == 1

    marked = client.post("/v1/notifications/read-kind/system",
                         headers=headers).json()
    assert marked["marked_read"] >= 2
    deleted = client.delete("/v1/notifications/read",
                            headers=headers).json()
    assert deleted["deleted"] >= 2
    after = client.get("/v1/notifications/stats", headers=headers).json()
    assert after["read"] == 0


def test_preference_schema_reset_and_diff():
    headers = _headers()
    schema = client.get("/v1/preferences/schema", headers=headers).json()["schema"]
    assert "it" in schema["language"]["options"]
    assert schema["timezone"]["default"] == "Europe/Rome"

    changed = client.put("/v1/preferences", json={"values": {
        "language": "ru", "theme": "light"}}, headers=headers).json()
    assert changed["changed"]["language"] == {"from": "ar", "to": "ru"}

    reset = client.post("/v1/preferences/reset", headers=headers).json()
    assert reset["preferences"]["language"] == "ar"
    assert reset["preferences"]["theme"] == "dark"
    assert "language" in reset["changed"]


def test_import_validation_and_export_summary():
    headers = _headers()
    client.post("/v1/memory", json={
        "title": "خطة", "content": "أربعين ألف سطر", "tags": ["nova"],
    }, headers=headers)
    summary = client.get("/v1/data/export/summary", headers=headers).json()
    assert summary["memories"] >= 1
    assert summary["contains_secrets"] is False

    report = client.post("/v1/data/import/validate", json={
        "export_version": 1,
        "memories": [
            {"title": "أ", "content": "واحد"},
            {"title": "أ", "content": "واحد"},
            {"title": "", "content": "ناقص"},
            "not-an-object",
        ],
        "preferences": {"language": "it"},
    }, headers=headers).json()
    assert report["memories_usable"] == 1
    assert report["memories_skipped"] == 3
    assert report["preferences_valid"] is True
    assert report["contains_secrets"] is False

    bad = client.post("/v1/data/import/validate",
                      json={"export_version": 99}, headers=headers)
    assert bad.status_code == 422

    # A non-numeric importance must not crash a real import.
    imported = client.post("/v1/data/import", json={
        "memories": [{"title": "مرونة", "content": "أهمية غريبة",
                      "importance": "high"}],
    }, headers=headers)
    assert imported.status_code == 200
    assert imported.json()["memories_added"] == 1


def test_metrics_latency_snapshot_present():
    headers = _headers()
    data = client.get("/v1/metrics", headers=headers).json()
    latency = data["runtime"]["latency"]
    assert latency["samples"] > 0
    assert latency["average_ms"] is not None
    assert "p95_within_ms" in latency


def test_plan_risk_fields_and_dispatch_stats():
    plan = client.post("/v1/plan", json={
        "instruction": "delete the old report and publish a summary"}).json()
    assert plan["risk_level"] == "high"
    assert plan["requires_human_approval"] is True
    assert plan["allowed"] is True

    headers = _headers()
    created = client.post("/v1/dispatch", json={
        "instruction": "اكتب كود بايثون واختبره"}, headers=headers)
    assert created.status_code in (200, 201)

    from nova_api.db import SessionLocal
    from nova_api.models import User
    from nova_api.services.dispatch import dispatch_stats
    from sqlalchemy import select

    with SessionLocal() as db:
        user = db.scalars(select(User).order_by(User.created_at.desc())).first()
        stats = dispatch_stats(db, user.id)
    assert stats["total"] >= 1
    assert stats["steps_total"] >= 1
    assert 0 <= stats["average_progress_percent"] <= 100


def test_database_health_and_production_warnings_shape():
    from nova_api.config import production_warnings
    from nova_api.db import database_health

    health = database_health()
    assert health["status"] == "connected"
    assert health["table_count"] >= 1
    assert "nova_users" in health["tables"]

    warnings = production_warnings()
    assert isinstance(warnings, list)
    assert all(isinstance(item, str) for item in warnings)


def test_orchestrator_intake_risk_and_cancel():
    from nova_api.schemas.tasks import TaskCreate, TaskStatus
    from nova_api.services.orchestrator import Orchestrator

    intake = Orchestrator()
    safe = intake.submit(TaskCreate(instruction="summarize the report"))
    assert safe.status == TaskStatus.QUEUED
    risky = intake.submit(TaskCreate(instruction="delete the old report"))
    assert risky.status == TaskStatus.AWAITING_APPROVAL
    assert risky.requires_human_approval is True
    blocked = intake.submit(TaskCreate(instruction="wipe database"))
    assert blocked.status == TaskStatus.REJECTED

    cancelled = intake.cancel(safe.id)
    assert cancelled.status == TaskStatus.CANCELLED
    assert intake.stats()["total"] == 3
    assert len(intake.list_tasks(TaskStatus.REJECTED)) == 1


def test_request_id_and_timing_headers():
    response = client.get("/health", headers={"X-Request-ID": "nova-test-123"})
    assert response.status_code == 200
    assert response.headers["x-request-id"] == "nova-test-123"
    assert float(response.headers["x-response-time-ms"]) >= 0


def test_model_inventory_lists_core_tables():
    from nova_api.models import model_inventory

    inventory = {entry["table"]: entry for entry in model_inventory()}
    assert "nova_users" in inventory
    assert "email" in inventory["nova_users"]["columns"]
    assert inventory["nova_users"]["primary_key"] == ["id"]


def test_api_info_is_public_and_secret_free():
    response = client.get("/api-info")
    assert response.status_code == 200
    data = response.json()
    assert data["service"] == "NOVA EXECUTOR"
    assert data["tools"] > 0
    assert data["approval_gated_tools"] >= 2
    assert "secret" not in str(data).lower()
