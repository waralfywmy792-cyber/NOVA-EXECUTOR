from datetime import datetime, timezone, timedelta
from uuid import uuid4
import pytest
from fastapi.testclient import TestClient
from nova_api.main import app
from nova_api.config import settings
from nova_api.db import initialize_database, SessionLocal
from nova_api.models import Task
from nova_api.worker import process_next_task, recover_stale_tasks

settings.auth_secret = "worker-test-secret-with-at-least-32-characters"
initialize_database()
client = TestClient(app)

def signed_in():
    response = client.post("/v1/auth/register", json={
        "email":f"{uuid4().hex}@example.com","password":"NOVA-worker-test-password!"
    })
    return {"Authorization":"Bearer "+response.json()["access_token"]}

@pytest.mark.asyncio
async def test_worker_claims_and_completes_scheduled_task(monkeypatch):
    monkeypatch.setattr(settings, "ai_provider", "openai")
    monkeypatch.setattr(settings, "ai_api_key", "test-server-key-for-worker")
    async def fake_pipeline(instruction, api_key=None):
        assert api_key == "test-server-key-for-worker"
        return {"pipeline":"worker-test","agents":[
            {"key":"brain","output":"plan"},{"key":"analyst","output":"analysis"},
            {"key":"shadow","output":"review"}],"external_actions_executed":False}
    monkeypatch.setattr("nova_api.worker.run_agent_pipeline", fake_pipeline)
    headers = signed_in()
    task = client.post("/v1/tasks",headers=headers,json={"instruction":"Analyze public information"}).json()
    queued = client.post(f"/v1/tasks/{task['id']}/run",headers=headers)
    assert queued.status_code == 202
    assert queued.json()["status"] == "scheduled"
    for _ in range(10):
        if not await process_next_task():
            break
    result = client.get(f"/v1/tasks/{task['id']}",headers=headers).json()
    assert result["status"] == "completed"
    assert result["result"]["pipeline"] == "worker-test"
    assert result["progress"] == 100
    assert result["attempt"] == 1
    assert await process_next_task() is False

def test_worker_recovers_stale_running_tasks():
    headers = signed_in()
    user_id = client.get("/v1/auth/me", headers=headers).json()["id"] if False else None
    registration = client.post("/v1/auth/register", json={
        "email":f"{uuid4().hex}@example.com","password":"NOVA-worker-test-password!"
    })
    user_id = registration.json()["user_id"]
    stale_time = datetime.now(timezone.utc) - timedelta(minutes=settings.worker_stale_minutes + 2)
    with SessionLocal() as db:
        task = Task(user_id=user_id, instruction="Stale test task", status="running",
                    started_at=stale_time, plan={})
        db.add(task)
        db.commit()
        task_id = task.id
    recovered = recover_stale_tasks()
    assert recovered >= 1
    with SessionLocal() as db:
        task = db.get(Task, task_id)
        assert task.status == "scheduled"
        assert task.started_at is None

def test_user_can_cancel_queued_task_and_cannot_cancel_it_twice():
    headers = signed_in()
    created = client.post("/v1/tasks", headers=headers,
                          json={"instruction":"Summarize a public document"})
    assert created.status_code == 202
    task_id = created.json()["id"]
    cancelled = client.post(f"/v1/tasks/{task_id}/cancel", headers=headers)
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    assert client.post(f"/v1/tasks/{task_id}/cancel", headers=headers).status_code == 409

def test_user_cannot_cancel_another_users_task():
    owner = signed_in()
    stranger = signed_in()
    created = client.post("/v1/tasks", headers=owner,
                          json={"instruction":"Summarize a public document"})
    task_id = created.json()["id"]
    assert client.post(f"/v1/tasks/{task_id}/cancel", headers=stranger).status_code == 404

from types import SimpleNamespace

from nova_api.models import Approval
from nova_api.services.llm import AIProviderError, AIProviderNotConfigured
from nova_api.worker import (
    classify_failure, effective_priority, queue_snapshot,
    retry_delay_seconds, retry_schedule, should_retry,
)


def test_retry_policy_backoff_jitter_and_classification():
    assert retry_delay_seconds(1) == settings.worker_retry_base_seconds
    assert retry_delay_seconds(2) == settings.worker_retry_base_seconds * 2
    assert retry_delay_seconds(50) == settings.worker_retry_max_seconds
    # Jitter is deterministic per task and only ever adds delay.
    jittered = retry_delay_seconds(1, jitter_key="task-1")
    assert jittered == retry_delay_seconds(1, jitter_key="task-1")
    assert settings.worker_retry_base_seconds <= jittered <= \
        settings.worker_retry_base_seconds * 1.25
    assert retry_schedule(3) == [retry_delay_seconds(1),
                                 retry_delay_seconds(2)]
    assert should_retry(1) is True
    assert should_retry(settings.worker_max_attempts) is False
    assert should_retry(1, retryable=False) is False
    assert classify_failure(AIProviderError("boom")) == {
        "kind": "provider_error", "retryable": True}
    assert classify_failure(AIProviderNotConfigured("x"))["retryable"] is False
    assert classify_failure(ValueError("bug"))["kind"] == "internal_error"


def test_effective_priority_ages_waiting_tasks_with_cap():
    now = datetime.now(timezone.utc)
    fresh = SimpleNamespace(priority=3, created_at=now)
    waiting = SimpleNamespace(priority=0,
                              created_at=now - timedelta(minutes=35))
    ancient = SimpleNamespace(priority=-2,
                              created_at=now - timedelta(days=2))
    assert effective_priority(fresh, now) == 3
    assert effective_priority(waiting, now) == 3
    assert effective_priority(ancient, now) == 3  # -2 + capped boost of 5


def test_queue_snapshot_shape():
    snapshot = queue_snapshot()
    assert snapshot["scheduled"] == snapshot["scheduled_ready"] + \
        snapshot["scheduled_waiting"]
    assert snapshot["max_attempts"] == settings.worker_max_attempts
    assert snapshot["retry_schedule_seconds"] == retry_schedule()


def _create_task(headers, instruction, priority=0):
    response = client.post("/v1/tasks", headers=headers, json={
        "instruction": instruction, "priority": priority})
    assert response.status_code == 202, response.text
    return response.json()


def test_task_filters_sort_stats_priority_and_isolation():
    owner, stranger = signed_in(), signed_in()
    low = _create_task(owner, "Summarize the alpha document", priority=-5)
    urgent = _create_task(owner, "Summarize the beta document", priority=9)
    gated = _create_task(owner, "delete my account please", priority=2)
    assert urgent["priority_label"] == "urgent"
    assert urgent["can_run"] is True and urgent["is_terminal"] is False
    assert gated["status"] == "awaiting_approval"
    assert gated["requires_human_approval"] is True

    by_priority = client.get("/v1/tasks?sort=priority", headers=owner).json()
    assert [t["id"] for t in by_priority] == [
        urgent["id"], gated["id"], low["id"]]
    queued = client.get("/v1/tasks?status=queued&search=alpha",
                        headers=owner).json()
    assert [t["id"] for t in queued] == [low["id"]]
    assert client.get("/v1/tasks?min_priority=5", headers=owner).json()[0][
        "id"] == urgent["id"]
    assert client.get("/v1/tasks?risk=bogus", headers=owner).status_code == 400
    page = client.get("/v1/tasks?sort=oldest&limit=1&offset=1",
                      headers=owner).json()
    assert [t["id"] for t in page] == [urgent["id"]]

    stats = client.get("/v1/tasks/stats", headers=owner).json()
    assert stats["total"] == 3
    assert stats["by_status"]["queued"] == 2
    assert stats["awaiting_approval"] == 1
    assert stats["by_priority_label"]["urgent"] == 1
    # Another user sees none of it.
    assert client.get("/v1/tasks", headers=stranger).json() == []
    assert client.get("/v1/tasks/stats", headers=stranger).json()["total"] == 0

    updated = client.post(f"/v1/tasks/{low['id']}/priority",
                          headers=owner, json={"priority": 7})
    assert updated.status_code == 200
    assert updated.json()["priority_label"] == "high"
    assert client.post(f"/v1/tasks/{low['id']}/priority",
                       headers=stranger,
                       json={"priority": 1}).status_code == 404
    audit = client.get(f"/v1/tasks/{low['id']}/audit", headers=owner).json()
    assert [e["event_type"] for e in audit["events"]] == [
        "task.created", "task.priority_changed"]
    assert client.get(f"/v1/tasks/{low['id']}/audit",
                      headers=stranger).status_code == 404


def test_failed_task_retry_and_terminal_guards():
    headers = signed_in()
    task = _create_task(headers, "Summarize a public document")
    # Not failed yet: retry and priority rules reject invalid transitions.
    assert client.post(f"/v1/tasks/{task['id']}/retry",
                       headers=headers).status_code == 409
    with SessionLocal() as db:
        row = db.get(Task, task["id"])
        row.status = "failed"
        row.progress = 40
        row.attempts = 3
        db.commit()
    retried = client.post(f"/v1/tasks/{task['id']}/retry", headers=headers)
    assert retried.status_code == 202
    assert retried.json()["status"] == "queued"
    assert retried.json()["progress"] == 0
    assert retried.json()["can_retry"] is False
    cancelled = client.post(f"/v1/tasks/{task['id']}/cancel", headers=headers)
    assert cancelled.json()["is_terminal"] is True
    # Cancelled work cannot be resurrected or reprioritized.
    assert client.post(f"/v1/tasks/{task['id']}/retry",
                       headers=headers).status_code == 409
    assert client.post(f"/v1/tasks/{task['id']}/priority", headers=headers,
                       json={"priority": 5}).status_code == 409


def test_approvals_filters_summary_expiry_and_audit_summary():
    owner, stranger = signed_in(), signed_in()
    task = _create_task(owner, "delete my account please")
    approvals = client.get("/v1/approvals?decision=pending&kind=task",
                           headers=owner).json()
    assert len(approvals) == 1
    approval = approvals[0]
    assert approval["task_id"] == task["id"]
    assert approval["can_decide"] is True
    assert approval["expiry_state"] in {"open", "expiring_soon"}
    assert client.get("/v1/approvals?decision=bogus",
                      headers=owner).status_code == 400
    assert client.get(f"/v1/approvals/{approval['id']}",
                      headers=stranger).status_code == 404
    summary = client.get("/v1/approvals/summary", headers=owner).json()
    assert summary["pending"] == 1 and summary["by_kind"] == {"task": 1}
    assert client.get("/v1/approvals/summary",
                      headers=stranger).json()["total"] == 0

    # Force expiry: the sweep rejects the waiting task and audits it.
    with SessionLocal() as db:
        row = db.get(Approval, approval["id"])
        row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        db.commit()
    swept = client.post("/v1/approvals/expire-sweep", headers=owner)
    assert swept.json() == {"expired": 1}
    assert client.get(f"/v1/tasks/{task['id']}",
                      headers=owner).json()["status"] == "rejected"
    expired = client.get("/v1/approvals?decision=expired",
                         headers=owner).json()
    assert [a["id"] for a in expired] == [approval["id"]]
    assert expired[0]["can_decide"] is False
    # Deciding an expired approval is a 410, not a silent success.
    assert client.post(f"/v1/approvals/{approval['id']}", headers=owner,
                       json={"decision": "approved"}).status_code == 410

    audit = client.get("/v1/audit?prefix=approval.", headers=owner).json()
    assert [e["event_type"] for e in audit] == ["approval.expired"]
    audit_summary = client.get("/v1/audit/summary", headers=owner).json()
    assert audit_summary["by_prefix"]["task"] >= 1
    assert audit_summary["by_prefix"]["approval"] == 1
    assert audit_summary["tasks_touched"] == 1
    assert audit_summary["last_event_at"] is not None
    stranger_summary = client.get("/v1/audit/summary",
                                  headers=stranger).json()
    # Only the stranger's own registration event; none of the owner's.
    assert "approval" not in stranger_summary["by_prefix"]
    assert stranger_summary["tasks_touched"] == 0
