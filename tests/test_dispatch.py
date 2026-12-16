"""Multi-agent dispatch: plan split, step tracking, progress, failure."""
from uuid import uuid4

from fastapi.testclient import TestClient

from nova_api.config import settings
from nova_api.db import initialize_database
from nova_api.main import app
from nova_api.services.dispatch import build_steps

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


def test_code_instruction_dispatches_coder_tester_security():
    steps = build_steps("اكتب كود بايثون يصلح البق")
    assert [s["agent"] for s in steps] == ["coder", "tester", "security"]
    assert steps[0]["status"] == "running"
    assert steps[1]["depends_on"] == 0


def test_dispatch_lifecycle_and_progress():
    headers = _headers()
    created = client.post("/v1/dispatch", json={
        "instruction": "ابحث عن أفضل طريقة لتعلم الإيطالية",
    }, headers=headers)
    assert created.status_code == 201
    assignment = created.json()
    assert assignment["status"] == "running"
    assert assignment["progress_percent"] == 0
    total = len(assignment["steps"])

    for i in range(total):
        advanced = client.post(
            f"/v1/dispatch/{assignment['id']}/advance",
            json={"result": f"step {i} done"}, headers=headers,
        )
        assert advanced.status_code == 200
    final = advanced.json()
    assert final["status"] == "completed"
    assert final["progress_percent"] == 100
    assert all(s["status"] == "done" for s in final["steps"])

    again = client.post(f"/v1/dispatch/{assignment['id']}/advance",
                        json={}, headers=headers)
    assert again.status_code == 409


def test_dispatch_failure_skips_remaining_steps():
    headers = _headers()
    created = client.post("/v1/dispatch", json={
        "instruction": "احجز موقع على الإنترنت",
    }, headers=headers).json()
    failed = client.post(f"/v1/dispatch/{created['id']}/fail",
                         json={"reason": "site unavailable"}, headers=headers)
    assert failed.status_code == 200
    body = failed.json()
    assert body["status"] == "failed"
    assert body["steps"][0]["status"] == "failed"
    assert all(s["status"] == "skipped" for s in body["steps"][1:])


def test_dispatch_is_isolated_per_user():
    owner = _headers()
    created = client.post("/v1/dispatch", json={
        "instruction": "حلل البيانات",
    }, headers=owner).json()
    stranger = _headers()
    assert client.get(f"/v1/dispatch/{created['id']}",
                      headers=stranger).status_code == 404
