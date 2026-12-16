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
from nova_api.services.llm import AIProviderUnavailableError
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

    async def stub_pipeline(instruction, api_key=None):
        done.append(instruction)
        return {"pipeline": "t", "agents": [{"key": "brain"}]}

    monkeypatch.setattr("nova_api.worker.run_agent_pipeline", stub_pipeline)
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
        raise AIProviderUnavailableError("provider down")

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


RICH_HTML = """<html lang="ar"><head><title>صفحة غنية</title>
<meta charset="utf-8">
<meta name="description" content="وصف الصفحة">
<meta name="author" content="NOVA Team">
<meta name="keywords" content="nova, browser, agent">
<meta name="robots" content="index,follow">
<meta property="og:title" content="OG Title">
<meta property="og:image" content="https://example.com/cover.png">
<meta name="twitter:card" content="summary">
<link rel="canonical" href="/canonical-page">
<base href="https://example.com/docs/">
</head><body>
<h1>Main heading</h1><h2>Section <em>one</em></h2><h3>Deep</h3>
<p>Some readable words for counting purposes here.</p>
<a href="guide.html" rel="noopener">Guide</a>
<a href="guide.html">Guide duplicate</a>
<a href="https://other.example.net/x">External</a>
<a href="mailto:a@example.com">Mail</a>
<img src="pic.png" alt="A picture">
<img src="data:image/png;base64,AAAA" alt="inline">
<form action="/submit"><input name="q"></form>
<table><tr><td>cell</td></tr></table>
</body></html>"""


def test_extract_page_rich_structure():
    page = extract_page(RICH_HTML, "https://example.com/start")
    assert page["title"] == "صفحة غنية"
    assert page["description"] == "وصف الصفحة"
    assert page["author"] == "NOVA Team"
    assert page["keywords"] == ["nova", "browser", "agent"]
    assert page["robots"] == "index,follow"
    assert page["language"] == "ar"
    assert page["charset"] == "utf-8"
    # <base> rebases the canonical link and relative anchors/images.
    assert page["canonical_url"] == "https://example.com/canonical-page"
    assert page["open_graph"]["title"] == "OG Title"
    assert page["twitter"]["card"] == "summary"
    assert page["headings"] == [
        {"level": 1, "text": "Main heading"},
        {"level": 2, "text": "Section one"},
        {"level": 3, "text": "Deep"},
    ]
    urls = [link["url"] for link in page["links"]]
    assert urls == ["https://example.com/docs/guide.html",
                    "https://other.example.net/x"]
    assert page["links"][0]["text"] == "Guide"  # first anchor text wins
    assert page["links"][0]["rel"] == "noopener"
    assert page["links"][0]["internal"] is True
    assert page["links"][1]["internal"] is False
    assert page["links_seen"] == 3
    assert page["links_truncated"] is False
    assert page["images"] == [
        {"url": "https://example.com/docs/pic.png", "alt": "A picture"}]
    assert page["forms"] == 1 and page["tables"] == 1
    assert page["word_count"] > 10
    assert page["reading_time_minutes"] > 0


def test_extract_page_caps_and_unclosed_markup():
    many_links = "".join(
        f'<a href="/p{i}">link {i}</a>' for i in range(20))
    page = extract_page(f"<body>{many_links}<a href='/last'>unclosed",
                        "https://example.com/", max_links=5)
    assert len(page["links"]) == 5
    assert page["links_seen"] == 21
    assert page["links_truncated"] is True
    headings = "".join(f"<h2>Heading {i}</h2>" for i in range(150))
    page = extract_page(headings, "https://example.com/")
    assert len(page["headings"]) == 100
    long_text = "<p>" + ("word " * 500) + "</p>"
    page = extract_page(long_text, "https://example.com/", max_text=100)
    assert len(page["text"]) == 100 and page["text_truncated"] is True
    assert page["word_count"] == 500


def test_extract_page_title_falls_back_to_open_graph():
    page = extract_page(
        '<meta property="og:title" content="Only OG"><p>body</p>',
        "https://example.com/")
    assert page["title"] == "Only OG"
    assert page["description"] == ""


def test_fetch_page_plain_text_keeps_shape():
    transport = httpx.MockTransport(lambda request: httpx.Response(
        200, text="plain hello world",
        headers={"content-type": "text/plain; charset=utf-8"}))
    safe = SafeHttpClient(allowlist=["example.com"], transport=transport,
                          resolver=lambda host: ["93.184.216.34"])
    page = fetch_page("https://example.com/notes.txt", client=safe)
    assert page["is_html"] is False
    assert page["text"] == "plain hello world"
    assert page["links"] == [] and page["headings"] == []
    assert page["word_count"] == 3


def test_fetch_page_rejects_bad_url_and_http_error():
    transport = httpx.MockTransport(
        lambda request: httpx.Response(404, text="nope"))
    safe = SafeHttpClient(allowlist=["example.com"], transport=transport,
                          resolver=lambda host: ["93.184.216.34"])
    with pytest.raises(Exception, match="HTTP 404"):
        fetch_page("https://example.com/missing", client=safe)
    with pytest.raises(Exception, match="https"):
        fetch_page("http://example.com/", client=safe)
    with pytest.raises(Exception, match="whitespace"):
        fetch_page("https://example.com/a b", client=safe)


def test_browser_policy_and_validate_endpoints(monkeypatch):
    monkeypatch.setattr(settings, "integration_allowed_hosts", "example.com")
    monkeypatch.setattr("nova_api.routes.browser.dns_resolver",
                        lambda host: ["93.184.216.34"])
    assert client.get("/v1/browser/policy").status_code == 401
    headers = _headers()
    policy = client.get("/v1/browser/policy", headers=headers)
    assert policy.status_code == 200
    body = policy.json()
    assert body["configured"] is True
    assert body["allowlisted_hosts"] == 1
    assert "example.com" not in policy.text  # host names stay private
    ok = client.post("/v1/browser/validate", headers=headers,
                     json={"url": "https://example.com/page"})
    assert ok.status_code == 200
    assert ok.json()["valid"] is True
    assert ok.json()["host"] == "example.com"
    assert ok.json()["fetched"] is False
    # Validation created no approval.
    assert client.get("/v1/approvals", headers=headers).json() == []
    bad = client.post("/v1/browser/validate", headers=headers,
                      json={"url": "https://evil.example.net/"})
    assert bad.status_code == 400
    private = client.post("/v1/browser/validate", headers=headers,
                          json={"url": "https://127.0.0.1/admin"})
    assert private.status_code == 400



def test_browser_batch_history_requests_and_cancel_isolation(monkeypatch):
    monkeypatch.setattr(settings, "integration_allowed_hosts", "example.com")
    monkeypatch.setattr("nova_api.routes.browser.dns_resolver",
                        lambda host: ["93.184.216.34"])
    owner = _headers()
    stranger = _headers()
    batch = client.post("/v1/browser/validate-batch", headers=owner, json={
        "urls": ["https://example.com/a?token=secret",
                 "https://example.com/a?token=secret",
                 "https://evil.example.net/", "http://example.com/"]})
    assert batch.status_code == 200
    body = batch.json()
    assert (body["valid"], body["invalid"], body["unique"]) == (1, 2, 3)
    assert body["results"][1]["duplicate"] is True
    assert body["fetched"] is False
    denied = client.post("/v1/browser/fetch", headers=owner,
                         json={"url": "https://example.com/page?x=1"})
    assert denied.status_code == 403
    approval_id = denied.json()["detail"]["approval_id"]
    mine = client.get("/v1/browser/requests", headers=owner).json()
    assert mine["pending"] == 1
    assert mine["requests"][0]["host"] == "example.com"
    assert "token" not in str(mine)
    assert client.get("/v1/browser/requests",
                      headers=stranger).json()["count"] == 0
    foreign = client.post(
        f"/v1/browser/requests/{approval_id}/cancel", headers=stranger)
    assert foreign.status_code == 404
    history = client.get("/v1/browser/history", headers=owner).json()
    assert history["count"] >= 2
    assert "secret" not in str(history)
    assert client.get("/v1/browser/history",
                      headers=stranger).json()["count"] == 0
    cancelled = client.post(
        f"/v1/browser/requests/{approval_id}/cancel", headers=owner)
    assert cancelled.status_code == 200
    assert cancelled.json()["decision"] == "rejected"
    again = client.post(
        f"/v1/browser/requests/{approval_id}/cancel", headers=owner)
    assert again.status_code == 409
    assert client.get("/v1/browser/requests?decision=bogus",
                      headers=owner).status_code == 400


def test_page_analysis_keywords_quality_markdown_and_compare():
    from nova_api.services.browser import (
        classify_links,
        compare_pages,
        extract_keywords,
        page_quality_report,
        page_to_markdown,
    )

    page = extract_page(
        "<html><head><title>Nova Nova Guide</title></head><body>"
        "<h1>Nova basics</h1><h2>Advanced nova</h2>"
        "<p>nova executor nova sandbox guide</p>"
        "<img src='/a.png'><form></form>"
        "<a href='/x.pdf'>file</a> "
        "<a href='https://other.example/y' rel='nofollow'>out</a>"
        "</body></html>", "https://example.com/start")
    page["url"] = "https://example.com/start"
    links = classify_links(page)
    assert links["counts"] == {"download": 1, "external": 1}
    assert links["external_hosts"] == ["other.example"]
    assert links["nofollow"] == 1
    keywords = extract_keywords(page, limit=3)
    assert keywords[0] == {"word": "nova", "count": 8}
    quality = page_quality_report(page)
    codes = {row["code"] for row in quality["issues"]}
    assert {"missing_description", "forms_present",
            "images_missing_alt"} <= codes
    markdown = page_to_markdown(page, max_chars=500)
    assert markdown.startswith("# Nova Nova Guide")
    assert "## Links" in markdown
    changed = dict(page, title="New title", word_count=99,
                   headings=[{"level": 1, "text": "Different"}],
                   links=[], text="different")
    diff = compare_pages(page, changed)
    assert diff["title_changed"] is True
    assert diff["headings_added"] == ["Different"]
    assert diff["links_removed"]
    assert diff["word_count_delta"] == 99 - page["word_count"]
