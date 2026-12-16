"""Long-term memory CRUD, search, and per-user isolation."""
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


def test_memory_crud_and_search():
    headers = _headers()
    created = client.post("/v1/memory", json={
        "title": "لغة صابر", "content": "بيتعلم إيطالي وروسي مع بعض",
        "tags": ["Languages", "sabir"], "importance": 5, "pinned": True,
    }, headers=headers)
    assert created.status_code == 201
    entry_id = created.json()["id"]
    assert created.json()["tags"] == ["languages", "sabir"]

    found = client.get("/v1/memory", params={"q": "إيطالي"}, headers=headers)
    assert [m["id"] for m in found.json()["memories"]] == [entry_id]
    by_tag = client.get("/v1/memory", params={"tag": "languages"}, headers=headers)
    assert len(by_tag.json()["memories"]) == 1

    updated = client.patch(f"/v1/memory/{entry_id}",
                           json={"content": "بيتعلم إيطالي وروسي كل يوم"},
                           headers=headers)
    assert updated.status_code == 200
    assert "كل يوم" in updated.json()["content"]

    assert client.delete(f"/v1/memory/{entry_id}", headers=headers).status_code == 204
    assert client.get(f"/v1/memory/{entry_id}", headers=headers).status_code == 404


def test_memory_is_isolated_per_user():
    owner = _headers()
    created = client.post("/v1/memory", json={
        "title": "سر", "content": "خاص بصاحبه",
    }, headers=owner)
    entry_id = created.json()["id"]
    stranger = _headers()
    assert client.get(f"/v1/memory/{entry_id}", headers=stranger).status_code == 404
    assert client.get("/v1/memory", headers=stranger).json()["memories"] == []
