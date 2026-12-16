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
    registered = client.post("/v1/auth/register", json={
        "email":f"{uuid4().hex}@example.com","password":"NOVA-worker-test-password!"
    })
    headers = {"Authorization":"Bearer "+registered.json()["access_token"]}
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
    assert await process_next_task() is False

def test_worker_recovers_stale_running_tasks():
    registered = client.post("/v1/auth/register", json={
        "email":f"{uuid4().hex}@example.com","password":"NOVA-worker-test-password!"
    })
    user_id = registered.json()["user_id"]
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
