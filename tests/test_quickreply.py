"""Quick Reply tests: training-lab data only, isolation and cache verified."""
import time
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from nova_api.config import settings
from nova_api.db import initialize_database
from nova_api.main import app
from nova_api.services import quickreply as svc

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


def test_detect_intent_arabic_and_english():
    assert svc.detect_intent("السلام عليكم")["intent"] == "greeting"
    assert svc.detect_intent("شكراً جزيلاً")["intent"] == "thanks"
    assert svc.detect_intent("عامل ايه النهارده")["intent"] == "status"
    assert svc.detect_intent("hello there")["intent"] == "greeting"
    assert svc.detect_intent("thank you very much")["intent"] == "thanks"
    assert svc.detect_intent("what can you do")["intent"] == "help"
    unknown = svc.detect_intent("اكتب قصيدة عن البحر")
    assert unknown["intent"] == "unknown"
    assert unknown["confidence"] == 0.0


def test_shortcuts_are_exact_and_fast():
    result = svc.detect_intent("abilities")
    assert result["intent"] == "help"
    assert result["confidence"] == 1.0
    assert result["shortcut"] is True
    assert svc.detect_intent("كمل")["intent"] == "continue"


def test_detect_rejects_empty_and_oversized():
    with pytest.raises(svc.QuickReplyError):
        svc.detect_intent("   ")
    with pytest.raises(svc.QuickReplyError):
        svc.detect_intent("x" * (svc.MAX_TEXT_CHARS + 1))


def test_template_validation():
    good = svc.validate_template({
        "slug": "demo-reply", "title": "رد تدريبي", "body": "أهلاً {name}",
        "keywords": ["تجربة تدريبية"], "language": "ar"})
    assert good["intent"] == "demo-reply"
    with pytest.raises(svc.QuickReplyError):
        svc.validate_template({"slug": "Bad Slug!", "title": "x",
                               "body": "y", "keywords": ["z"]})
    with pytest.raises(svc.QuickReplyError):
        svc.validate_template({"slug": "ok-slug", "title": "x",
                               "body": "y", "keywords": []})
    with pytest.raises(svc.QuickReplyError):
        svc.validate_template({"slug": "ok-slug", "title": "x",
                               "body": "y", "keywords": ["z"],
                               "language": "fr"})


def test_render_template_only_name():
    assert svc.render_template("أهلاً {name}", "صابر") == "أهلاً صابر"
    assert svc.render_template("قيمة {secret}", "x") == "قيمة {secret}"
    assert "<script>" not in svc.render_template("hi {name}",
                                                   "<script>alert(1)")


def test_cache_ttl_lru_and_hash_keys():
    cache = svc.ReplyCache(max_entries=2, ttl_seconds=60)
    key = cache.key("user-1", "سلام تدريبي", "ar")
    assert "سلام" not in key  # hash only, never raw text
    cache.put(key, {"reply": "أهلاً"})
    assert cache.get(key)["reply"] == "أهلاً"
    cache.put("b", {"reply": "b"})
    cache.put("c", {"reply": "c"})  # evicts the LRU entry
    assert cache.get(key) is None
    stats = cache.stats()
    assert stats["entries"] == 2
    assert stats["hits"] == 1

    expiring = svc.ReplyCache(max_entries=4, ttl_seconds=0)
    expiring.put("k", {"reply": "x"})
    time.sleep(0.01)
    assert expiring.get("k") is None


def test_reply_endpoint_builtin_and_unknown():
    headers = _headers()
    greeting = client.post("/v1/quickreply/reply",
                           json={"text": "السلام عليكم"}, headers=headers)
    assert greeting.status_code == 200
    body = greeting.json()
    assert body["intent"] == "greeting"
    assert body["source"] == "builtin"
    assert body["needs_ai"] is False
    assert body["duration_ms"] >= 0

    unknown = client.post(
        "/v1/quickreply/reply",
        json={"text": "اشرح نظرية النسبية بالتفصيل"}, headers=headers)
    assert unknown.json()["needs_ai"] is True
    assert unknown.json()["reply"] is None


def test_reply_is_cached_second_time():
    headers = _headers()
    first = client.post("/v1/quickreply/reply",
                        json={"text": "شكرا ليك"}, headers=headers).json()
    second = client.post("/v1/quickreply/reply",
                         json={"text": "شكرا ليك"}, headers=headers).json()
    assert first["cached"] is False
    assert second["cached"] is True
    assert second["reply"] == first["reply"]


def test_owner_template_wins_and_is_isolated():
    owner, stranger = _headers(), _headers()
    saved = client.put("/v1/quickreply/templates", json={
        "slug": "demo-hours", "intent": "demo_hours", "language": "ar",
        "title": "مواعيد تدريبية", "body": "مواعيدنا التدريبية من ٩ لـ ٥",
        "keywords": ["مواعيد العمل التدريبية"]}, headers=owner)
    assert saved.status_code == 200

    reply = client.post("/v1/quickreply/reply",
                        json={"text": "ايه مواعيد العمل التدريبية"},
                        headers=owner).json()
    assert reply["source"] == "template"
    assert "٩" in reply["reply"]

    # The stranger has no such template and cannot see or delete it.
    other = client.post("/v1/quickreply/reply",
                        json={"text": "ايه مواعيد العمل التدريبية"},
                        headers=stranger).json()
    assert other["source"] != "template"
    assert client.get("/v1/quickreply/templates",
                      headers=stranger).json()["templates"] == []
    assert client.delete("/v1/quickreply/templates/demo-hours",
                         headers=stranger).status_code == 404


def test_stats_catalog_and_auth_required():
    assert client.get("/v1/quickreply/stats").status_code == 401
    headers = _headers()
    client.post("/v1/quickreply/reply", json={"text": "تمام"},
                headers=headers)
    stats = client.get("/v1/quickreply/stats", headers=headers).json()
    assert stats["builtin_intents"] >= 8
    assert stats["speed"]["samples"] >= 1
    assert stats["cache"]["max_entries"] == svc.CACHE_MAX_ENTRIES
    catalog = client.get("/v1/quickreply/catalog", headers=headers).json()
    intents = {entry["intent"] for entry in catalog["intents"]}
    assert {"greeting", "help", "status"} <= intents


def test_audit_never_contains_request_text():
    headers = _headers()
    marker = "علامة-تدريبية-سرية-٩٩"
    client.post("/v1/quickreply/reply",
                json={"text": f"السلام عليكم {marker}"}, headers=headers)
    audit = client.get("/v1/audit", headers=headers)
    if audit.status_code == 200:
        assert marker not in audit.text
