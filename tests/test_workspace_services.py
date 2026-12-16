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

    from sqlalchemy import select

    from nova_api.db import SessionLocal
    from nova_api.models import User
    from nova_api.services.dispatch import dispatch_stats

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


def test_notification_bulk_unread_digest_purge_and_validation():
    headers = _headers()
    for theme in ("light", "dark", "light"):
        client.put("/v1/preferences", json={"values": {"theme": theme}},
                   headers=headers)
    listed = client.get("/v1/notifications?kind=system",
                        headers=headers).json()
    ids = [n["id"] for n in listed["notifications"]]
    assert len(ids) >= 2
    assert client.get("/v1/notifications?kind=bogus",
                      headers=headers).status_code == 422
    assert client.post("/v1/notifications/read-kind/bogus",
                       headers=headers).status_code == 422

    summary = client.get("/v1/notifications/unread-summary",
                         headers=headers).json()
    assert summary["unread"] >= 2
    assert summary["by_kind"]["system"] >= 2
    digest = client.get("/v1/notifications/digest?hours=24",
                        headers=headers).json()
    assert digest["total"] >= 2 and digest["latest"]

    bulk = client.post("/v1/notifications/bulk-read", headers=headers,
                       json={"ids": ids + [
                           "00000000-0000-0000-0000-000000000001"]}).json()
    assert bulk["not_found"] == 1 and bulk["marked_read"] >= 1
    unread = client.post(f"/v1/notifications/{ids[0]}/unread",
                         headers=headers).json()
    assert unread["is_read"] is False
    # Purge with a 1-day cutoff must not delete today's notifications.
    purged = client.post("/v1/notifications/purge", headers=headers,
                         json={"older_than_days": 1}).json()
    assert purged["deleted"] == 0
    deleted = client.post("/v1/notifications/bulk-delete", headers=headers,
                          json={"ids": ids}).json()
    assert deleted["deleted"] == len(ids)

def test_notification_dedupe_window():
    from sqlalchemy import select

    from nova_api.db import SessionLocal
    from nova_api.models import User
    from nova_api.services.notifications import notify

    headers = _headers()
    client.put("/v1/preferences", json={"values": {"theme": "light"}},
               headers=headers)
    with SessionLocal() as db:
        user = db.scalars(select(User).order_by(
            User.created_at.desc())).first()
        first = notify(db, user.id, "Dedupe me", "same body",
                       kind="info", dedupe_minutes=60)
        db.commit()
        second = notify(db, user.id, "Dedupe me", "same body",
                        kind="info", dedupe_minutes=60)
        db.commit()
        assert first.id == second.id

def test_preference_new_keys_presets_profile_and_single_read():
    headers = _headers()
    updated = client.put("/v1/preferences", headers=headers, json={
        "values": {"chat_context_messages": 30, "memory_enabled": False,
                   "date_format": "dmy", "first_day_of_week": "saturday",
                   "compact_mode": True}})
    assert updated.status_code == 200, updated.text
    assert updated.json()["preferences"]["chat_context_messages"] == 30
    for bad in ({"chat_context_messages": 0},
                {"chat_context_messages": True},
                {"date_format": "ymd"}, {"memory_enabled": "yes"}):
        assert client.put("/v1/preferences", headers=headers,
                          json={"values": bad}).status_code == 422
    assert client.put("/v1/preferences", headers=headers,
                      json={"values": {}}).status_code == 422

    one = client.get("/v1/preferences/chat_context_messages",
                     headers=headers).json()
    assert one["value"] == 30 and one["schema"]["max"] == 60
    assert client.get("/v1/preferences/nope",
                      headers=headers).status_code == 404

    presets = client.get("/v1/preferences/presets",
                         headers=headers).json()["presets"]
    assert "arabic_mobile" in presets and "focus" in presets
    applied = client.post("/v1/preferences/preset/focus",
                          headers=headers).json()
    assert applied["preferences"]["notifications_enabled"] is False
    assert client.post("/v1/preferences/preset/nope",
                       headers=headers).status_code == 422

    profile = client.get("/v1/preferences/export", headers=headers).json()
    assert profile["profile_version"] == 1
    other = _headers()
    imported = client.post("/v1/preferences/import", headers=other,
                           json=profile).json()
    assert imported["preferences"]["chat_context_messages"] == 10
    assert client.post("/v1/preferences/import", headers=other, json={
        "profile_version": 99, "preferences": {}}).status_code == 422

def test_metrics_activity_health_and_runtime_detail():
    headers = _headers()
    client.post("/v1/tasks", headers=headers,
                json={"instruction": "Summarize a public article"})
    activity = client.get("/v1/metrics/activity?days=7",
                          headers=headers).json()
    assert len(activity["series"]) == 7
    assert activity["totals"]["tasks"] >= 1
    assert activity["series"][-1]["tasks"] >= 1

    health = client.get("/v1/metrics/health", headers=headers).json()
    assert health["workspace"]["status"] in ("ok", "attention")
    assert "status_classes" in health["runtime"]
    data = client.get("/v1/metrics", headers=headers).json()
    runtime = data["runtime"]
    assert runtime["status_classes"]["2xx"] > 0
    assert runtime["requests_last_minute"] > 0
    assert "p50_within_ms" in runtime["latency"]
    assert "error_rate_percent" in runtime

def test_export_sections_checksum_csv_markdown_and_conversation_import():
    headers = _headers()
    client.post("/v1/memory", headers=headers, json={
        "title": "هدف", "content": "أربعون ألف سطر", "tags": ["nova"]})
    client.post("/v1/tasks", headers=headers,
                json={"instruction": "Summarize the export report"})
    client.post("/v1/conversations", headers=headers,
                json={"title": "محادثة للتصدير"})

    only_tasks = client.get("/v1/data/export?sections=tasks",
                            headers=headers).json()
    assert "tasks" in only_tasks and "memories" not in only_tasks
    assert only_tasks["counts"]["tasks"] >= 1
    assert client.get("/v1/data/export?sections=bogus",
                      headers=headers).status_code == 422

    exported = client.get("/v1/data/export", headers=headers).json()
    assert exported["checksum"]
    assert exported["truncated"]["tasks"] is False
    report = client.post("/v1/data/import/validate", headers=headers,
                         json=exported).json()
    assert report["checksum_valid"] is True
    tampered = dict(exported, memories=exported["memories"] + [
        {"title": "مزيف", "content": "تم العبث"}])
    assert client.post("/v1/data/import/validate", headers=headers,
                       json=tampered).json()["checksum_valid"] is False
    assert client.post("/v1/data/import", headers=headers,
                       json=tampered).status_code == 422
    secret_payload = {"memories": [], "api_key": "sk-should-not-import"}
    assert client.post("/v1/data/import", headers=headers,
                       json=secret_payload).status_code == 422

    csv_response = client.get("/v1/data/export.csv?section=tasks",
                              headers=headers)
    assert csv_response.status_code == 200
    assert "instruction,status" in csv_response.text
    assert "Summarize the export report" in csv_response.text
    assert client.get("/v1/data/export.csv?section=bogus",
                      headers=headers).status_code == 422
    markdown = client.get("/v1/data/export.md", headers=headers)
    assert markdown.text.startswith("# NOVA workspace export")
    assert "Checksum:" in markdown.text

    other = _headers()
    payload = dict(exported)
    payload["import_options"] = {"conversations": True,
                                 "notifications": True}
    imported = client.post("/v1/data/import", headers=other,
                           json=payload).json()
    assert imported["conversations_added"] >= 1
    again = client.post("/v1/data/import", headers=other,
                        json=payload).json()
    assert again["conversations_added"] == 0  # duplicates skipped
    titles = [c["title"] for c in client.get(
        "/v1/conversations", headers=other).json()]
    assert "محادثة للتصدير" in titles
import pytest

from nova_api.routes.metrics import (
    _activity_summary,
    _compare_periods,
    _health_score,
)
from nova_api.services import preferences as prefs_svc
from nova_api.services.tools import ToolError, run_tool


def out(name, args):
    return run_tool(name, args)["output"]
def test_locale_and_data_shaping_tools():
    arabic = out("format_number", {"value": 1234567.891, "language": "ar"})
    assert arabic["text"] == "١٬٢٣٤٬٥٦٧٫٨٩"
    italian = out("format_number", {"value": -1234.5, "language": "it"})
    assert italian["text"] == "-1.234,50"
    western = out("format_number", {"value": 1000, "language": "en", "decimals": 0})
    assert western["text"] == "1,000"
    duration = out("duration_format", {"seconds": 90061})
    assert duration["breakdown"] == {"days": 1, "hours": 1, "minutes": 1, "seconds": 1}
    assert duration["clock"] == "25:01:01" and "يوم" in duration["text"]
    english = out("duration_format", {"seconds": 3661, "language": "en"})
    assert english["text"] == "1 hour, 1 minute, 1 second"
    shifted = out("time_arithmetic", {"time": "23:30", "minutes": 90})
    assert shifted["result_hhmm"] == "01:00" and shifted["day_offset"] == 1
    back = out("time_arithmetic", {"time": "00:15", "minutes": -30})
    assert back["result_hhmm"] == "23:45" and back["day_offset"] == -1
    with pytest.raises(ToolError):
        out("time_arithmetic", {"time": "25:00", "minutes": 1})
    week = out("week_dates", {"date": "2026-12-16", "first_day": "saturday"})
    assert week["week_start"] == "2026-12-12"
    assert week["week_end"] == "2026-12-18" and len(week["days"]) == 7
    assert [d["date"] for d in week["days"] if d["is_input_date"]] == \
        ["2026-12-16"]
    ranged = out("date_range", {"start": "2026-12-14", "end": "2026-12-20", "weekdays_only": True})
    assert ranged["count"] == 5 and ranged["dates"][-1] == "2026-12-18"
    with pytest.raises(ToolError):
        out("date_range", {"start": "2026-12-20", "end": "2026-12-14"})
    pivot = out("pivot_table", { "rows": [{"city": "Cairo", "kind": "a", "n": 2},
                 {"city": "Cairo", "kind": "b", "n": 3},
                 {"city": "Rome", "kind": "a", "n": 5}],
        "row_key": "city", "column_key": "kind", "value_key": "n"})
    assert pivot["columns"] == ["a", "b"] and pivot["table"][0] == {"row": "Cairo",
                                 "cells": {"a": 2.0, "b": 3.0}}
    assert pivot["table"][1]["cells"]["b"] is None
    counted = out("pivot_table", { "rows": [{"c": "x", "k": "a"}, {"c": "x", "k": "a"}],
        "row_key": "c", "column_key": "k"})
    assert counted["table"][0]["cells"]["a"] == 2.0
    with pytest.raises(ToolError):
        out("pivot_table", {"rows": [{"c": "x"}], "row_key": "c", "column_key": "k"})
    schema = out("json_schema", {"data": [{"a": 1, "b": "x"}, {"a": 2}]})
    assert schema["required_keys"] == ["a"] and schema["optional_keys"] == ["b"]
    assert schema["key_types"] == {"a": ["integer"], "b": ["string"]}
    keywords = out("extract_keywords", {
        "text": "البرمجة جميلة والبرمجة مفيدة. تعلم البرمجة كل يوم"})
    assert keywords["keywords"][0]["count"] >= 2 and keywords["total_words"] >= 5
    with pytest.raises(ToolError):
        out("extract_keywords", {"text": "the and of"})
def test_tools_chain_pipelines_outputs_and_gates_approval():
    headers = _headers()
    chained = client.post("/v1/tools/chain", headers=headers, json={ "steps": [
            {"name": "extract_keywords", "args": {"text": "nova nova executor code code"}},
            {"name": "descriptive_stats", "args": {"numbers": [1, 2, 3, 4]}},
            {"name": "calc", "args": {"expression": "6*7"}},
        ]})
    assert chained.status_code == 200, chained.text
    body = chained.json()
    assert body["summary"] == {**body["summary"], "succeeded": 3,
                               "failed": 0, "stopped_early": False}
    assert body["final_output"]["result"] == 42 and body["results"][1]["output"]["mean"] == 2.5
    # $from feeds an earlier output field into a later step.
    fed = client.post("/v1/tools/chain", headers=headers, json={ "steps": [
            {"name": "frequency_table", "args": {"values": ["a", "b", "a"]}},
            {"name": "descriptive_stats", "args": {"numbers": {"$from": "0.table"}}},
        ], "stop_on_error": False}).json()
    assert fed["results"][0]["ok"] is True
    assert fed["results"][1]["ok"] is False  # table rows are not numbers
    gated = client.post("/v1/tools/chain", headers=headers, json={ "steps": [{"name": "http_get",
                   "args": {"url": "https://example.com"}},
                  {"name": "calc", "args": {"expression": "1+1"}}]}).json()
    assert gated["summary"]["approval_required"] == 1 and gated["summary"]["stopped_early"] is True
    assert gated["summary"]["executed"] == 1
    bad_ref = client.post("/v1/tools/chain", headers=headers, json={ "steps": [{"name": "calc",
                   "args": {"expression": {"$from": "3.result"}}}]}).json()
    assert bad_ref["results"][0]["ok"] is False and "has not run" in bad_ref["results"][0]["error"]
    assert client.post("/v1/tools/chain", headers=headers, json={"steps": []}).status_code == 422
def test_tools_validate_coverage_permissions_and_related():
    headers = _headers()
    validated = client.post("/v1/tools/validate", headers=headers, json={
        "items": [{"name": "calc", "args": {"expression": "1+1"}}, {"name": "http_get",
                   "args": {"url": "https://example.com"}},
                  {"name": "nope", "args": {}}]}).json()
    assert validated["summary"] == {"requested": 3, "valid": 2, "invalid": 1,
                                    "approval_required": 1}
    assert validated["results"][0]["args_types"] == { "expression": "str"}
    coverage = client.get("/v1/tools/coverage", headers=headers).json()["coverage"]
    assert coverage["total"] >= 119 and coverage["example_coverage_percent"] == 100.0
    assert coverage["matrix"]["math"]["low"] >= 10 and coverage["approval_required"] == 2
    permissions = client.get("/v1/tools/permissions", headers=headers).json()
    assert permissions["total_tools"] == coverage["total"]
    by_name = {entry["permission"]: entry for entry in permissions["permissions"]}
    assert "descriptive_stats" in by_name["tools.math"]["tools"]
    category = client.get("/v1/tools/categories/finance", headers=headers).json()
    assert category["count"] >= 3 and all(tool["category"] == "finance"
               for tool in category["tools"])
    assert client.get("/v1/tools/categories/bogus", headers=headers).status_code == 404
    related = client.get("/v1/tools/descriptive_stats/related", headers=headers).json()
    assert related["count"] >= 3 and all(tool["name"] != "descriptive_stats"
               for tool in related["related_tools"])
    assert client.get("/v1/tools/nope/related", headers=headers).status_code == 404
    recommended = client.get("/v1/tools/recommend", headers=headers, params={"q": "إحصاء"}).json()
    assert recommended["recommendations"][0]["name"] in (
        "descriptive_stats", "histogram", "number_stats")
def test_tools_benchmark_and_audit_summary():
    headers = _headers()
    bench = client.post("/v1/tools/calc/benchmark", headers=headers, json={"iterations": 5})
    assert bench.status_code == 200, bench.text
    body = bench.json()
    assert body["iterations"] == 5
    assert body["min_ms"] <= body["average_ms"] <= body["max_ms"] \
        or body["min_ms"] <= body["median_ms"] <= body["max_ms"]
    assert client.post("/v1/tools/http_get/benchmark", headers=headers,
                       json={"iterations": 1}).status_code == 403
    assert client.post("/v1/tools/nope/benchmark", headers=headers,
                       json={"iterations": 1}).status_code == 404
    assert client.post("/v1/tools/calc/benchmark", headers=headers,
                       json={"iterations": 51}).status_code == 422
    client.post("/v1/tools/calc/run", headers=headers, json={"args": {"expression": "2+2"}})
    client.post("/v1/tools/calc/run", headers=headers,
                json={"args": {"expression": "not math !!"}})
    summary = client.get("/v1/tools/audit-summary", headers=headers).json()
    assert summary["executed"] >= 1 and summary["failed"] >= 1
    assert {"tool": "calc", "count": summary["by_tool"][0]["count"]} \
        in summary["by_tool"] or summary["by_tool"][0]["tool"] == "calc"
    assert summary["last_event_at"]
    # Argument values never appear in the audit summary.
    assert "2+2" not in str(summary)
def test_metrics_insights_runtime_latency_and_workspace():
    headers = _headers()
    client.post("/v1/memory", headers=headers, json={
        "title": "هدف", "content": "أربعون ألف سطر", "tags": ["nova"],
        "importance": 5, "pinned": True})
    client.post("/v1/memory", headers=headers, json={
        "title": "ملاحظة", "content": "اختبار", "tags": ["nova", "tests"]})
    client.post("/v1/tasks", headers=headers, json={"instruction": "Summarize the metrics report"})
    insights = client.get("/v1/metrics/insights", headers=headers).json()["insights"]
    assert insights["memories"]["total"] >= 2 and insights["memories"]["pinned"] >= 1
    assert insights["memories"]["top_tags"][0] == {"tag": "nova", "count": 2}
    assert insights["tasks"]["total"] >= 1 and "by_risk" in insights["tasks"]
    assert insights["activity_trend"]["direction"] in ( "up", "down", "flat")
    runtime = client.get("/v1/metrics/runtime", headers=headers).json()
    assert runtime["health"]["score"] >= 0 and runtime["health"]["grade"] in (
        "excellent", "good", "degraded", "poor")
    assert runtime["tools"]["total"] >= 119
    latency = client.get("/v1/metrics/latency", headers=headers).json()
    assert latency["latency"]["samples"] > 0 and latency["reading"]
    workspace = client.get("/v1/metrics/workspace", headers=headers).json()
    assert workspace["totals"]["memories"] >= 2
    assert workspace["top_memory_tags"][0]["tag"] == "nova"
    assert client.get("/v1/metrics/insights").status_code == 401
def test_metrics_activity_summary_compare_and_csv():
    headers = _headers()
    client.post("/v1/tasks", headers=headers, json={"instruction": "Summarize activity trends"})
    summary = client.get("/v1/metrics/activity/summary?days=14", headers=headers).json()
    assert summary["summary"]["days"] == 14 and summary["summary"]["totals"]["tasks"] >= 1
    assert summary["summary"]["active_days"] >= 1 and summary["summary"]["best_day"]["total"] >= 1
    assert len(summary["series"]) == 14
    comparison = client.get("/v1/metrics/activity/compare?days=7",
                            headers=headers).json()["comparison"]
    assert comparison["days"] == 7 and comparison["fields"]["tasks"]["recent"] >= 1
    assert comparison["direction"] in ("up", "down", "flat")
    csv_response = client.get("/v1/metrics/activity.csv?days=7", headers=headers)
    assert csv_response.status_code == 200
    lines = csv_response.text.strip().splitlines()
    assert lines[0] == "date,tasks,conversations,messages," \
                       "notifications,audit_events,total"
    assert len(lines) == 8 and client.get("/v1/metrics/activity/compare?days=46",
                      headers=headers).status_code == 422

def _series(totals):
    fields = ("tasks", "conversations", "messages", "notifications", "audit_events")
    return [{"date": f"2026-12-{index + 1:02d}", **{field: (total if field == "tasks" else 0)
                for field in fields}}
            for index, total in enumerate(totals)]
def test_activity_summary_streaks_and_best_day():
    summary = _activity_summary(_series([1, 2, 0, 3, 3, 3, 0, 5]))
    assert summary["active_days"] == 6 and summary["longest_active_streak_days"] == 3
    assert summary["current_active_streak_days"] == 1
    assert summary["best_day"] == {"date": "2026-12-08", "total": 5}
    assert summary["quietest_day"]["total"] == 0 and summary["busiest_field"] == "tasks"
    empty = _activity_summary([])
    assert empty["grand_total"] == 0 and empty["best_day"] is None
def test_compare_periods_and_health_score_units():
    comparison = _compare_periods(_series([1, 1, 1, 1, 3, 3, 3, 3]), 4)
    assert comparison["recent_total"] == 12 and comparison["previous_total"] == 4
    assert comparison["change_percent"] == 200.0 and comparison["direction"] == "up"
    healthy = _health_score({"error_rate_percent": 0.0, "total_requests": 100,
                             "status_classes": {"5xx": 0},
                             "latency": {"p95_within_ms": 50}})
    assert healthy["score"] == 100.0 and healthy["grade"] == "excellent"
    degraded = _health_score({"error_rate_percent": 10.0, "total_requests": 100,
                              "status_classes": {"5xx": 10},
                              "latency": {"p95_within_ms": 1250}})
    assert degraded["score"] < 50 and degraded["grade"] == "poor" and len(degraded["reasons"]) == 3
def test_preference_analytics_locale_timezone_and_groups():
    headers = _headers()
    client.put("/v1/preferences", headers=headers, json={
        "values": {"language": "it", "theme": "light"}})
    analytics = client.get("/v1/preferences/analytics", headers=headers).json()["analytics"]
    assert analytics["changed_count"] == 2
    assert set(analytics["changed_from_default"]) == {"language", "theme"}
    assert analytics["groups"]["appearance"]["values"]["theme"] == "light"
    locale = client.get("/v1/preferences/locale", headers=headers).json()["locale"]
    assert locale["language"] == "it" and locale["direction"] == "ltr"
    assert locale["decimal_separator"] == ","
    changed = client.get("/v1/preferences/changed", headers=headers).json()
    assert changed["count"] == 2 and changed["changed"]["theme"] == {"from": "dark", "to": "light"}
    groups = client.get("/v1/preferences/groups", headers=headers).json()["groups"]
    appearance = {entry["key"]: entry for entry in groups["appearance"]["settings"]}
    assert appearance["theme"]["changed"] is True
    assert appearance["theme"]["schema"]["type"] == "choice"
    zone = client.get("/v1/preferences/timezone", headers=headers, params={"zone": "Africa/Cairo",
                              "at": "2026-12-16T12:00:00Z"}).json()
    assert zone["timezone"]["utc_offset_hours"] == 2.0
    assert zone["timezone"]["local"].startswith("2026-12-16T14:00")
    assert client.get("/v1/preferences/timezone", headers=headers,
                      params={"zone": "Nowhere/Nope"}).status_code == 422
    assert client.get("/v1/preferences/timezone", headers=headers,
                      params={"at": "not-a-date"}).status_code == 422
def test_preference_preview_validate_suggest_and_preset_detail():
    headers = _headers()
    preview = client.post("/v1/preferences/preview", headers=headers,
                          json={"values": {"theme": "light"}}).json()
    assert preview["valid"] is True and preview["changed"]["theme"]["to"] == "light"
    current = client.get("/v1/preferences", headers=headers).json()["preferences"]
    assert current["theme"] == "dark"  # preview saved nothing
    assert client.post("/v1/preferences/preview", headers=headers,
                       json={"values": {"theme": "neon"}}).status_code == 422
    assert client.post("/v1/preferences/preview", headers=headers,
                       json={"values": {}}).status_code == 422
    validated = client.post("/v1/preferences/validate", headers=headers,
                            json={"values": {"theme": "light", "language": "xx",
                                             "bogus": 1}}).json()
    assert validated["valid_count"] == 1 and validated["invalid_count"] == 2
    assert validated["all_valid"] is False
    suggested = client.post("/v1/preferences/suggest-preset",
                            headers=headers, json={"values": {}}).json()
    assert suggested["suggested"] in prefs_svc.PRESETS
    assert len(suggested["ranking"]) == len(prefs_svc.PRESETS)
    detail = client.get("/v1/preferences/presets/focus", headers=headers).json()
    assert detail["preset"] == "focus" and "notifications_enabled" in detail["would_change"]
    assert client.get("/v1/preferences/presets/nope", headers=headers).status_code == 404
def test_preference_single_update_reset_locale_defaults_download():
    headers = _headers()
    updated = client.put("/v1/preferences/theme", headers=headers, json={"value": "light"})
    assert updated.status_code == 200, updated.text and updated.json()["value"] == "light"
    assert updated.json()["changed"]["theme"]["to"] == "light"
    assert client.put("/v1/preferences/theme", headers=headers,
                      json={"value": "neon"}).status_code == 422
    assert client.put("/v1/preferences/bogus", headers=headers,
                      json={"value": 1}).status_code == 404
    reset = client.delete("/v1/preferences/theme", headers=headers)
    assert reset.json()["value"] == "dark" and client.delete("/v1/preferences/bogus",
                         headers=headers).status_code == 404
    client.put("/v1/preferences", headers=headers, json={
        "values": {"language": "ar", "date_format": "iso", "first_day_of_week": "monday"}})
    applied = client.post("/v1/preferences/locale-defaults", headers=headers).json()
    assert applied["preferences"]["date_format"] == "dmy"
    assert applied["preferences"]["first_day_of_week"] == "saturday"
    download = client.get("/v1/preferences/export/download", headers=headers)
    assert download.status_code == 200
    assert "nova-preferences.json" in \
        download.headers["content-disposition"]
    assert download.json()["profile_version"] == 1
    preview = client.post("/v1/preferences/import/preview", headers=headers, json={
                              "profile_version": 1,
                              "preferences": {"theme": "light"}}).json()
    assert preview["valid"] is True and preview["changed"]["theme"]["to"] == "light"
    invalid = client.post("/v1/preferences/import/preview", headers=headers, json={
                              "preferences": {"theme": "neon"}}).json()
    assert invalid["valid"] is False and client.post("/v1/preferences/import/preview",
                       headers=headers, json={ "profile_version": 99,
                           "preferences": {"theme": "light"}}
                       ).status_code == 422
def test_preference_service_analytics_units():
    analytics = prefs_svc.preference_analytics( {"notifications_enabled": False, "theme": "light"})
    assert analytics["notifications"]["any_enabled"] is False
    assert analytics["customisation_percent"] > 0
    suggested = prefs_svc.suggest_preset(
        {"language": "ar", "compact_mode": True, "theme": "dark"})
    assert suggested["suggested"] == "arabic_mobile"
    bundle = prefs_svc.locale_bundle({"language": "ar"})
    assert bundle["direction"] == "rtl"
    info = prefs_svc.timezone_info("Europe/Rome")
    assert info["timezone"] == "Europe/Rome" and info["weekday_arabic"]
    with pytest.raises(prefs_svc.PreferenceError):
        prefs_svc.timezone_info("Nowhere/Nope")
def test_data_analytics_sections_analyze_and_plan():
    headers = _headers()
    client.post("/v1/memory", headers=headers, json={
        "title": "هدف", "content": "أربعون ألف سطر", "tags": ["nova"],
        "importance": 5, "pinned": True})
    analytics = client.get("/v1/data/export/analytics", headers=headers).json()
    assert analytics["counts"]["memories"] >= 1 and analytics["top_tags"][0]["tag"] == "nova"
    assert analytics["contains_secrets"] is False and analytics["checksum_valid"] is True
    sections = client.get("/v1/data/sections", headers=headers).json()
    assert "memories" in sections["sections"] and sections["import_caps"]["memories"] == 200
    assert any(entry["format"] == "csv" for entry in sections["formats"])
    payload = {"memories": [ {"title": "a", "content": "x", "tags": ["t"], "importance": 4},
        {"title": "a", "content": "x", "tags": ["t"]}],
        "tasks": [{"status": "completed", "risk": "low"}],
        "conversations": [{"title": "c", "messages": [ {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "hello"}]}],
        "notifications": [{"kind": "info", "is_read": False}]}
    profile = client.post("/v1/data/import/analyze", headers=headers, json=payload).json()
    assert profile["duplicate_memories"] == 1 and profile["tasks_by_status"] == {"completed": 1}
    assert profile["messages_by_role"] == {"assistant": 1, "user": 1}
    assert profile["unread_notifications"] == 1
    assert any("duplicate" in warning for warning in profile["warnings"])
    plan = client.post("/v1/data/import/plan", headers=headers, json=payload).json()
    assert plan["ready"] is True and plan["blockers"] == []
    assert plan["estimated_additions"]["memories"] == 1
    assert plan["estimated_additions"]["conversations"] == 0
    opted = dict(payload, import_options={"conversations": True})
    plan2 = client.post("/v1/data/import/plan", headers=headers, json=opted).json()
    assert plan2["estimated_additions"]["conversations"] == 1
    blocked = client.post("/v1/data/import/plan", headers=headers, json={
        "memories": [], "api_key": "should-not-be-here"}).json()
    assert blocked["ready"] is False and blocked["blockers"]
def test_data_checksum_download_and_preview():
    headers = _headers()
    client.post("/v1/memory", headers=headers, json={
        "title": "هدف", "content": "محتوى", "tags": []})
    exported = client.get("/v1/data/export", headers=headers).json()
    verified = client.post("/v1/data/checksum", headers=headers, json=exported).json()
    assert verified["valid"] is True and verified["computed_checksum"] == exported["checksum"]
    tampered = dict(exported, memories=[])
    assert client.post("/v1/data/checksum", headers=headers,
                       json=tampered).json()["valid"] is False
    bare = client.post("/v1/data/checksum", headers=headers, json={"memories": []}).json()
    assert bare["valid"] is None and bare["checksum_present"] is False
    download = client.get("/v1/data/export/download", headers=headers)
    assert download.status_code == 200
    assert "nova-workspace.json" in download.headers["content-disposition"]
    assert download.json()["checksum"]
    preview = client.post("/v1/data/export/preview", headers=headers,
                          json={"sections": ["memories"]}).json()
    assert preview["sections"] == ["memories"] and preview["counts"]["memories"] >= 1
    assert "memories" not in preview  # profile only, no content
    assert client.post("/v1/data/export/preview", headers=headers,
                       json={"sections": ["bogus"]}).status_code == 422
    assert client.get("/v1/data/sections").status_code == 401
def test_metrics_weekdays_and_preference_group_reset():
    headers = _headers()
    client.post("/v1/tasks", headers=headers, json={"instruction": "Summarize weekday activity"})
    body = client.get("/v1/metrics/activity/weekdays?days=28", headers=headers).json()
    assert len(body["weekdays"]) == 7 and sum(b["days"] for b in body["weekdays"]) == 28
    assert body["busiest_weekday"] in {b["weekday"] for b in body["weekdays"]}
    assert body["weekday_total"] + body["weekend_total"] >= 1
    client.put("/v1/preferences", headers=headers, json={"values": {
        "theme": "light", "language": "it", "notifications_enabled": False}})
    reset = client.post("/v1/preferences/reset-group", headers=headers,
                        json={"group": "appearance"}).json()
    assert reset["preferences"]["theme"] == "dark" and reset["preferences"]["language"] == "ar"
    assert reset["preferences"]["notifications_enabled"] is False
    assert client.post("/v1/preferences/reset-group", headers=headers,
                       json={"group": "bogus"}).status_code == 422
