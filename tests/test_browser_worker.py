"""Browser agent (mocked network) and stronger worker queue behaviour."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from nova_api.config import settings
from nova_api.db import SessionLocal, initialize_database
from nova_api.main import app
from nova_api.models import Task
from nova_api.services.browser import extract_page, fetch_page
from nova_api.services.integrations import SafeHttpClient
from nova_api.services.llm import AIProviderError
from nova_api.worker import process_next_task, recover_stale_tasks, retry_delay_seconds

settings.auth_secret = "test-only-secret-that-is-long-enough-123456"
initialize_database()
client = TestClient(app)

HTML = """<html><head><title>Example Page</title><style>x{}</style></head>
<body><h1>Hello NOVA</h1><p>First paragraph.</p>
<script>alert(1)</script>
<a href="/about">About us</a> <a href="https://example.com/docs">Docs</a>
<a href="javascript:void(0)">bad</a></body></html>"""


def _headers():
    response = client.post("/v1/auth/register", json={
        "email": f"{uuid4().hex}@example.com",
        "password": "NOVA-browser-test-password!",
    })
    assert response.status_code == 201
    return {"Authorization": "Bearer " + response.json()["access_token"]}


def test_extract_page_title_text_links():
    page = extract_page(HTML, "https://example.com/")
    assert page["title"] == "Example Page"
    assert "Hello NOVA" in page["text"]
    assert "alert" not in page["text"]
    urls = [link["url"] for link in page["links"]]
    assert urls == ["https://example.com/about", "https://example.com/docs"]


def test_fetch_page_with_mock_transport():
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, text=HTML,
                                       headers={"content-type": "text/html"}))
    safe = SafeHttpClient(allowlist=["example.com"], transport=transport,
                          resolver=lambda host: ["93.184.216.34"])
    page = fetch_page("https://example.com/", client=safe)
    assert page["title"] == "Example Page"
    assert page["status"] == 200


def test_browser_fetch_requires_approval(monkeypatch):
    monkeypatch.setattr(settings, "integration_allowed_hosts", "example.com")
    monkeypatch.setattr("nova_api.routes.browser.dns_resolver",
                        lambda host: ["93.184.216.34"])
    headers = _headers()
    response = client.post("/v1/browser/fetch", headers=headers,
                           json={"url": "https://example.com/"})
    assert response.status_code == 403
    detail = response.json()["detail"]
    assert detail["approval_id"]
    approvals = client.get("/v1/approvals", headers=headers).json()
    assert approvals[0]["tool_name"] == "browser_fetch"
    assert approvals[0]["decision"] == "pending"
    # Non-allowlisted host is refused before any approval is created.
    refused = client.post("/v1/browser/fetch", headers=headers,
                          json={"url": "https://evil.example.net/"})
    assert refused.status_code == 400


def test_retry_backoff_is_capped(monkeypatch):
    monkeypatch.setattr(settings, "worker_retry_base_seconds", 2.0)
    monkeypatch.setattr(settings, "worker_retry_max_seconds", 10.0)
    assert retry_delay_seconds(1) == 2.0
    assert retry_delay_seconds(2) == 4.0
    assert retry_delay_seconds(9) == 10.0


def _scheduled_task(user_id, priority=0, available_at=None, attempts=0):
    with SessionLocal() as db:
        task = Task(user_id=user_id, instruction="Analyze public info",
                    status="scheduled", plan={}, priority=priority,
                    available_at=available_at, attempts=attempts)
        db.add(task)
        db.commit()
        return task.id


def _user_id():
    registration = client.post("/v1/auth/register", json={
        "email": f"{uuid4().hex}@example.com",
        "password": "NOVA-browser-test-password!",
    })
    return registration.json()["user_id"]


@pytest.mark.asyncio
async def test_worker_runs_highest_priority_first(monkeypatch):
    monkeypatch.setattr(settings, "ai_provider", "openai")
    monkeypatch.setattr(settings, "ai_api_key", "test-server-key")
    done = []

    async def fake_pipeline(instruction, api_key=None):
        done.append(instruction)
        return {"pipeline": "t", "agents": [{"key": "brain"}]}

    monkeypatch.setattr("nova_api.worker.run_agent_pipeline", fake_pipeline)
    user_id = _user_id()
    low = _scheduled_task(user_id, priority=-5)
    high = _scheduled_task(user_id, priority=9)
    future = _scheduled_task(
        user_id, priority=10,
        available_at=datetime.now(timezone.utc) + timedelta(hours=1))
    for _ in range(6):
        if not await process_next_task():
            break
    with SessionLocal() as db:
        assert db.get(Task, high).status == "completed"
        assert db.get(Task, high).progress == 100
        assert db.get(Task, high).stage == "completed"
        assert db.get(Task, low).status == "completed"
        # Backoff task is not due yet, so the worker leaves it alone.
        assert db.get(Task, future).status == "scheduled"


@pytest.mark.asyncio
async def test_worker_retry_sets_backoff(monkeypatch):
    monkeypatch.setattr(settings, "ai_provider", "openai")
    monkeypatch.setattr(settings, "ai_api_key", "test-server-key")
    monkeypatch.setattr(settings, "worker_max_attempts", 3)

    async def failing_pipeline(instruction, api_key=None):
        raise AIProviderError("provider down")

    monkeypatch.setattr("nova_api.worker.run_agent_pipeline", failing_pipeline)
    task_id = _scheduled_task(_user_id(), priority=10)
    assert await process_next_task() is True
    with SessionLocal() as db:
        task = db.get(Task, task_id)
        assert task.status == "scheduled"
        assert task.stage == "retry_wait"
        assert task.attempts == 1
        assert task.available_at is not None
        available = task.available_at
        if available.tzinfo is None:
            available = available.replace(tzinfo=timezone.utc)
        assert available > datetime.now(timezone.utc)


def test_stale_task_fails_when_attempts_exhausted(monkeypatch):
    monkeypatch.setattr(settings, "worker_max_attempts", 3)
    user_id = _user_id()
    stale = datetime.now(timezone.utc) - timedelta(
        minutes=settings.worker_stale_minutes + 2)
    with SessionLocal() as db:
        task = Task(user_id=user_id, instruction="stale", status="running",
                    started_at=stale, plan={}, attempts=3)
        db.add(task)
        db.commit()
        task_id = task.id
    assert recover_stale_tasks() >= 1
    with SessionLocal() as db:
        task = db.get(Task, task_id)
        assert task.status == "failed"
        assert task.stage == "stale_attempts_exhausted"
