from uuid import uuid4
import pytest
from fastapi.testclient import TestClient
from nova_api.main import app
from nova_api.config import settings
from nova_api.db import initialize_database
from nova_api.worker import process_next_task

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
    # Process earlier scheduled jobs too; another API test may have left one in the queue.
    for _ in range(10):
        if not await process_next_task():
            break
    result = client.get(f"/v1/tasks/{task['id']}",headers=headers).json()
    assert result["status"] == "completed"
    assert result["result"]["pipeline"] == "worker-test"
    assert await process_next_task() is False
