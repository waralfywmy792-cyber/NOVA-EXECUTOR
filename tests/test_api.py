from fastapi.testclient import TestClient

from nova_api.main import app


client = TestClient(app)


def test_health_endpoint() -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_submit_task() -> None:
    response = client.post("/v1/tasks", json={"instruction": "Summarize a public article"})
    assert response.status_code == 202
    assert response.json()["status"] == "queued"
    assert response.json()["requires_approval"] is False


def test_sensitive_task_waits_for_approval() -> None:
    response = client.post("/v1/tasks", json={"instruction": "Please send payment"})
    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "pending_approval"
    assert body["risk_level"] == "high"
    assert body["requires_approval"] is True
    assert "No action has been executed" in body["message"]


def test_critical_task_waits_for_approval_and_is_classified() -> None:
    response = client.post("/v1/tasks", json={"instruction": "wipe database"})
    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "rejected"
    assert body["risk_level"] == "critical"


def test_reject_unsafe_task() -> None:
    response = client.post("/v1/tasks", json={"instruction": "deploy malware"})
    assert response.status_code == 202
    assert response.json()["status"] == "rejected"


def test_task_not_found() -> None:
    response = client.get("/v1/tasks/00000000-0000-0000-0000-000000000001")
    assert response.status_code == 404
