"""Long-term memory: CRUD, Arabic normalization, classification, ranked
search, related/graph, duplicates, stale, summary, per-user isolation."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select

from nova_api.config import settings
from nova_api.db import SessionLocal, initialize_database
from nova_api.main import app
from nova_api.models import MemoryEntry, User
from nova_api.services.memory import (
    classify_memory,
    context_block,
    detect_language,
    normalize_text,
    significant_terms,
    tokenize,
)

settings.auth_secret = "test-secret-for-memory-tests-0123456789"
initialize_database()
client = TestClient(app)


def _register():
    email = f"{uuid4().hex}@example.com"
    response = client.post("/v1/auth/register", json={
        "email": email,
        "password": "NOVA-test-password-2026!",
    })
    assert response.status_code == 201
    return {"Authorization": "Bearer " + response.json()["access_token"]}, email


def _headers():
    return _register()[0]


def _create(headers, title, content, **extra):
    response = client.post("/v1/memory", json={
        "title": title, "content": content, **extra,
    }, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def _user_id(email):
    with SessionLocal() as db:
        return db.scalar(select(User).where(User.email == email)).id


# ---------------------------------------------------------------------------
# Normalization / classification units
# ---------------------------------------------------------------------------

def test_normalize_arabic_diacritics_and_tatweel():
    assert normalize_text("الذَّاكِرَةُ") == "الذاكره"
    assert normalize_text("ذاكـــرة") == "ذاكره"
    assert normalize_text("مَدْرَسَة") == normalize_text("مدرسه")


def test_normalize_arabic_letter_variants():
    assert normalize_text("إيطالي") == "ايطالي"
    assert normalize_text("آمن") == "امن"
    assert normalize_text("على") == "علي"          # ى -> ي
    assert normalize_text("موسيقى") == normalize_text("موسيقي")
    assert normalize_text("مدرسة") == normalize_text("مدرسه")  # ة -> ه
    assert normalize_text("سؤال") == "سوال"          # ؤ -> و


def test_normalize_digits_and_latin_accents():
    assert normalize_text("١٢٣٤٥") == "12345"       # Arabic-Indic
    assert normalize_text("۴۵۶") == "456"           # Eastern Arabic
    assert normalize_text("Café Über") == "cafe uber"


def test_tokenize_and_significant_terms_drop_stopwords():
    assert tokenize("تعلم الإيطالية في ٣٠ يوم") == [
        "تعلم", "الايطاليه", "في", "30", "يوم"]
    terms = significant_terms("the quick brown fox and the lazy dog")
    assert terms == {"quick", "brown", "fox", "lazy", "dog"}


def test_detect_language():
    assert detect_language("بيتعلم إيطالي كل يوم") == "ar"
    assert detect_language("learning Italian every day") == "en"
    assert detect_language("بيتعلم Italian كل يوم مع teacher") == "mixed"
    assert detect_language("12345 !!!") == "unknown"


def test_classify_arabic_learning_and_english_technology():
    learning = classify_memory("لغة صابر", "بيتعلم إيطالي وروسي كل يوم")
    assert learning["category"] == "learning"
    assert learning["category_ar"] == "تعلم"
    assert learning["language"] == "ar"
    assert learning["confidence"] > 0
    assert "learning" in learning["suggested_tags"]

    tech = classify_memory("Server notes", "The Python API runs on Linux")
    assert tech["category"] == "technology"
    assert tech["language"] == "en"


def test_classify_finance_health_travel_and_general():
    assert classify_memory("ميزانية", "دفع فاتورة البنك باليورو")[
        "category"] == "finance"
    assert classify_memory("نوم", "لازم أنام بدري عشان الصحة والتمرين")[
        "category"] == "health"
    assert classify_memory("رحلة", "حجز فندق وطيران للإجازة")[
        "category"] == "travel"
    general = classify_memory("ملحوظة", "حاجة عابرة من غير معنى واضح")
    assert general["category"] == "general"
    assert general["confidence"] == 0.0


def test_classify_tag_signal_weighs_heavily():
    result = classify_memory("ملحوظة", "كلام عام", tags=["work"])
    assert result["category"] == "work"
    assert result["scores"]["work"] >= 3.0


# ---------------------------------------------------------------------------
# CRUD (original contract) + automatic classification
# ---------------------------------------------------------------------------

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
    by_tag = client.get("/v1/memory", params={"tag": "languages"},
                        headers=headers)
    assert len(by_tag.json()["memories"]) == 1

    updated = client.patch(f"/v1/memory/{entry_id}",
                           json={"content": "بيتعلم إيطالي وروسي كل يوم"},
                           headers=headers)
    assert updated.status_code == 200
    assert "كل يوم" in updated.json()["content"]

    assert client.delete(f"/v1/memory/{entry_id}",
                         headers=headers).status_code == 204
    assert client.get(f"/v1/memory/{entry_id}",
                      headers=headers).status_code == 404


def test_memory_is_isolated_per_user():
    owner = _headers()
    created = client.post("/v1/memory", json={
        "title": "سر", "content": "خاص بصاحبه",
    }, headers=owner)
    entry_id = created.json()["id"]
    stranger = _headers()
    assert client.get(f"/v1/memory/{entry_id}",
                      headers=stranger).status_code == 404
    assert client.get("/v1/memory", headers=stranger).json()["memories"] == []


def test_create_without_tags_auto_classifies_and_tags():
    headers = _headers()
    created = _create(headers, "تعلم الروسي",
                      "درس روسي جديد وكلمات جديدة كل يوم")
    assert created["category"] == "learning"
    assert created["category_ar"] == "تعلم"
    assert "learning" in created["tags"]
    assert created["possible_duplicates"] == []


def test_update_reclassifies():
    headers = _headers()
    created = _create(headers, "ملحوظة", "كلام عام")
    assert created["category"] == "general"
    updated = client.patch(
        f"/v1/memory/{created['id']}",
        json={"title": "شغل", "content": "اجتماع مع المدير عن المشروع"},
        headers=headers).json()
    assert updated["category"] == "work"


# ---------------------------------------------------------------------------
# Ranked normalized search endpoint
# ---------------------------------------------------------------------------

def test_search_endpoint_matches_arabic_variants():
    headers = _headers()
    entry = _create(headers, "المدرسة الإيطالية",
                    "بيتعلم في المدرسة 30 كلمة كل يوم على الموبايل")
    for query in ("المدرسه", "المَدْرَسَة", "ايطاليه", "٣٠", "علي الموبايل"):
        found = client.get("/v1/memory/search", params={"q": query},
                           headers=headers)
        assert found.status_code == 200
        assert entry["id"] in [m["id"] for m in found.json()["memories"]], query
    body = client.get("/v1/memory/search", params={"q": "المدرسه"},
                      headers=headers).json()
    assert body["normalized_query"] == "المدرسه"
    assert body["memories"][0]["score"] > 0
    assert body["memories"][0]["matched_terms"]


def test_search_ranks_title_and_tags_above_content():
    headers = _headers()
    content_only = _create(headers, "ملحوظة يومية",
                           "اشتريت زعفران من السوق النهاردة")
    in_title = _create(headers, "زعفران", "ملحوظة قصيرة")
    tagged = _create(headers, "مشروعي", "شغل على المشروع", tags=["زعفران"])
    _create(headers, "أكل", "طبخت مكرونة بالصلصة")
    found = client.get("/v1/memory/search", params={"q": "زعفران"},
                       headers=headers).json()["memories"]
    ids = [memory["id"] for memory in found]
    assert set(ids) == {content_only["id"], in_title["id"], tagged["id"]}
    assert ids[-1] == content_only["id"]  # content-only match ranks last
    scores = [memory["score"] for memory in found]
    assert scores == sorted(scores, reverse=True)


def test_search_category_and_tag_filters_and_empty_query():
    headers = _headers()
    _create(headers, "درس إيطالي", "يتعلم إيطالي كل يوم", tags=["لغات"])
    _create(headers, "اجتماع", "اجتماع شغل مع المدير", tags=["شغل"])
    by_category = client.get("/v1/memory/search",
                             params={"category": "learning"},
                             headers=headers).json()["memories"]
    assert [m["title"] for m in by_category] == ["درس إيطالي"]
    by_tag = client.get("/v1/memory/search", params={"tag": "شغل"},
                        headers=headers).json()["memories"]
    assert [m["title"] for m in by_tag] == ["اجتماع"]
    everything = client.get("/v1/memory/search", headers=headers).json()
    assert everything["count"] == 2
    nothing = client.get("/v1/memory/search", params={"q": "زحل"},
                         headers=headers).json()
    assert nothing["count"] == 0 and nothing["memories"] == []


def test_list_query_uses_normalized_search():
    headers = _headers()
    entry = _create(headers, "المدرسة", "دروس كل يوم")
    found = client.get("/v1/memory", params={"q": "المدرسه"},
                       headers=headers).json()["memories"]
    assert [m["id"] for m in found] == [entry["id"]]


# ---------------------------------------------------------------------------
# Summary / related / graph / duplicates / stale
# ---------------------------------------------------------------------------

def test_summary_counts_categories_tags_and_text():
    headers = _headers()
    _create(headers, "درس إيطالي", "يتعلم إيطالي وروسي",
            tags=["لغات"], importance=5, pinned=True)
    _create(headers, "درس روسي", "يتعلم روسي وكلمات جديدة", tags=["لغات"])
    _create(headers, "اجتماع", "اجتماع شغل مع المدير عن المشروع",
            tags=["شغل"], importance=2)
    summary = client.get("/v1/memory/summary", headers=headers)
    assert summary.status_code == 200
    body = summary.json()
    assert body["total"] == 3 and body["pinned"] == 1
    assert body["category_counts"]["learning"] == 2
    assert body["category_counts"]["work"] == 1
    assert body["top_tags"][0] == {"tag": "لغات", "count": 2}
    assert body["languages"]["ar"] == 3
    assert body["importance_distribution"]["5"] == 1
    assert len(body["recent"]) == 3
    assert "3" in body["summary"] and "تعلم" in body["summary"]


def test_summary_for_new_user_is_empty_but_valid():
    body = client.get("/v1/memory/summary", headers=_headers()).json()
    assert body["total"] == 0
    assert body["categories"] == [] and body["top_tags"] == []
    assert body["summary"]


def test_related_memories_ranked_with_reasons():
    headers = _headers()
    base = _create(headers, "تعلم الإيطالية",
                   "بيتعلم إيطالي كل يوم دروس وكلمات", tags=["لغات"])
    close = _create(headers, "تعلم الروسية",
                    "بيتعلم روسي كل يوم دروس وكلمات", tags=["لغات"])
    _create(headers, "طبخ", "مكرونة بالصلصة والجبنة")
    response = client.get(f"/v1/memory/{base['id']}/related", headers=headers)
    assert response.status_code == 200
    related = response.json()["related"]
    assert related and related[0]["id"] == close["id"]
    assert base["id"] not in [item["id"] for item in related]
    assert related[0]["shared_tags"] == ["لغات"]
    assert related[0]["reasons"]
    assert related[0]["score"] > 0


def test_memory_graph_nodes_and_edges():
    headers = _headers()
    first = _create(headers, "إيطالي", "دروس إيطالي وكلمات جديدة",
                    tags=["لغات"])
    second = _create(headers, "روسي", "دروس روسي وكلمات جديدة",
                     tags=["لغات"])
    _create(headers, "طبخ", "مكرونة بالصلصة")
    graph = client.get("/v1/memory/graph", headers=headers).json()
    assert graph["node_count"] == 3
    pairs = {frozenset((edge["source"], edge["target"]))
             for edge in graph["edges"]}
    assert frozenset((first["id"], second["id"])) in pairs
    edge = next(edge for edge in graph["edges"]
                if {edge["source"], edge["target"]}
                == {first["id"], second["id"]})
    assert edge["shared_tags"] == ["لغات"] and edge["score"] >= 3


def test_duplicates_detected_and_reported_on_create():
    headers = _headers()
    first = _create(headers, "هدف السنة",
                    "عايز أتعلم إيطالي وروسي وأتكلم بطلاقة قبل نهاية السنة")
    second = _create(headers, "هدف السنة",
                     "عايز أتعلم إيطالي وروسي وأتكلم بطلاقة قبل نهاية السنة",
                     importance=5, pinned=True)
    assert second["possible_duplicates"]
    assert second["possible_duplicates"][0]["id"] == first["id"]
    assert second["possible_duplicates"][0]["similarity"] >= 0.9

    _create(headers, "طبخ", "مكرونة بالصلصة والجبنة على الغدا")
    body = client.get("/v1/memory/duplicates", headers=headers).json()
    assert body["count"] == 1
    pair = body["pairs"][0]
    assert {m["id"] for m in pair["memories"]} == {first["id"], second["id"]}
    assert pair["similarity"] >= 0.9
    assert pair["keep_id"] == second["id"]  # pinned + more important wins


def test_stale_memories_exclude_pinned_and_important():
    headers = _headers()
    old = _create(headers, "قديمة", "ملحوظة من زمان", importance=2)
    pinned = _create(headers, "مثبتة قديمة", "مهمة ومثبتة",
                     importance=2, pinned=True)
    important = _create(headers, "مهمة قديمة", "مهمة جدًا", importance=5)
    _create(headers, "جديدة", "لسه مكتوبة", importance=1)
    long_ago = datetime.now(timezone.utc) - timedelta(days=200)
    with SessionLocal() as db:
        for entry_id in (old["id"], pinned["id"], important["id"]):
            entry = db.get(MemoryEntry, entry_id)
            entry.updated_at = long_ago
            entry.created_at = long_ago
        db.commit()
    body = client.get("/v1/memory/stale", params={"days": 90},
                      headers=headers).json()
    assert [m["id"] for m in body["memories"]] == [old["id"]]
    assert body["memories"][0]["age_days"] >= 199
    summary = client.get("/v1/memory/summary", headers=headers).json()
    assert summary["stale_count"] == 1


def test_search_summary_related_graph_isolated_per_user():
    owner = _headers()
    entry = _create(owner, "سر التعلم", "بيتعلم إيطالي سرًا", tags=["سر"])
    stranger = _headers()
    assert client.get("/v1/memory/search", params={"q": "إيطالي"},
                      headers=stranger).json()["count"] == 0
    assert client.get("/v1/memory/summary",
                      headers=stranger).json()["total"] == 0
    assert client.get(f"/v1/memory/{entry['id']}/related",
                      headers=stranger).status_code == 404
    assert client.get("/v1/memory/graph",
                      headers=stranger).json()["node_count"] == 0
    assert client.get("/v1/memory/duplicates",
                      headers=stranger).json()["count"] == 0
    assert client.get("/v1/memory/stale",
                      headers=stranger).json()["count"] == 0


def test_context_block_uses_relevant_memories():
    headers, email = _register()
    _create(headers, "لغة صابر", "بيتعلم إيطالي وروسي كل يوم",
            importance=5, pinned=True)
    _create(headers, "طبخ", "مكرونة بالصلصة")
    with SessionLocal() as db:
        block = context_block(db, _user_id(email), query="الإيطالية")
    assert "لغة صابر" in block
    assert "[learning]" in block
    with SessionLocal() as db:
        assert context_block(db, _user_id(email) + "x") == ""


# ---------------------------------------------------------------------------
# Route-level memory filtering / aggregation / bulk / review
# ---------------------------------------------------------------------------

def test_list_filters_pinned_importance_language_and_pagination():
    headers = _headers()
    _create(headers, "درس إيطالي", "يتعلم إيطالي كل يوم",
            tags=["لغات"], importance=5, pinned=True)
    _create(headers, "درس روسي", "يتعلم روسي وكلمات جديدة",
            tags=["لغات"], importance=4)
    _create(headers, "Server notes", "The Python API runs on Linux",
            tags=["tech"], importance=2)
    pinned = client.get("/v1/memory", params={"pinned": True},
                        headers=headers).json()
    assert [m["title"] for m in pinned["memories"]] == ["درس إيطالي"]
    assert pinned["total"] == 1 and pinned["count"] == 1
    important = client.get("/v1/memory", params={"min_importance": 4},
                           headers=headers).json()
    assert important["total"] == 2
    english = client.get("/v1/memory", params={"language": "en"},
                         headers=headers).json()
    assert [m["title"] for m in english["memories"]] == ["Server notes"]
    page = client.get("/v1/memory",
                      params={"sort": "title", "limit": 2, "offset": 2},
                      headers=headers).json()
    assert page["total"] == 3 and len(page["memories"]) == 1
    assert page["filters"]["sort"] == "title"
    assert all("age_days" in m and "is_stale" in m for m in pinned["memories"])

def test_list_date_filters_and_invalid_range():
    headers = _headers()
    old = _create(headers, "قديمة", "ملحوظة من زمان")
    _create(headers, "جديدة", "لسه مكتوبة دلوقتي")
    long_ago = datetime.now(timezone.utc) - timedelta(days=200)
    with SessionLocal() as db:
        entry = db.get(MemoryEntry, old["id"])
        entry.updated_at = long_ago
        entry.created_at = long_ago
        db.commit()
    recent = client.get(
        "/v1/memory",
        params={"updated_after": (datetime.now(timezone.utc)
                                  - timedelta(days=7)).isoformat()},
        headers=headers).json()
    assert [m["title"] for m in recent["memories"]] == ["جديدة"]
    bad = client.get(
        "/v1/memory",
        params={"updated_after": "2026-12-20T00:00:00+00:00",
                "updated_before": "2026-12-01T00:00:00+00:00"},
        headers=headers)
    assert bad.status_code == 422

def test_search_filters_snippet_and_matched_in():
    headers = _headers()
    _create(headers, "زعفران", "ملحوظة عن السوق والطبخ",
            importance=5, pinned=True)
    _create(headers, "يوميات", "اشتريت زعفران من السوق النهاردة",
            importance=2)
    body = client.get("/v1/memory/search", params={"q": "زعفران"},
                      headers=headers).json()
    assert body["total"] == 2
    by_title = {m["title"]: m for m in body["memories"]}
    assert "title" in by_title["زعفران"]["matched_in"]
    assert "content" in by_title["يوميات"]["matched_in"]
    assert by_title["يوميات"]["snippet"]
    pinned = client.get("/v1/memory/search",
                        params={"q": "زعفران", "pinned": True},
                        headers=headers).json()
    assert [m["title"] for m in pinned["memories"]] == ["زعفران"]
    scored = client.get("/v1/memory/search",
                        params={"q": "زعفران", "min_score": 999},
                        headers=headers).json()
    assert scored["total"] == 0 and scored["count"] == 0
    second = client.get("/v1/memory/search",
                        params={"q": "زعفران", "limit": 1, "offset": 1},
                        headers=headers).json()
    assert second["total"] == 2 and len(second["memories"]) == 1

def test_tags_and_categories_aggregation():
    headers = _headers()
    _create(headers, "درس إيطالي", "يتعلم إيطالي كل يوم",
            tags=["لغات", "يومي"], importance=5, pinned=True)
    _create(headers, "درس روسي", "يتعلم روسي كل يوم",
            tags=["لغات"], importance=3)
    _create(headers, "اجتماع", "اجتماع شغل مع المدير", tags=["شغل"])
    tags = client.get("/v1/memory/tags", headers=headers).json()
    by_tag = {row["tag"]: row for row in tags["tags"]}
    assert by_tag["لغات"]["count"] == 2
    assert by_tag["لغات"]["pinned_count"] == 1
    assert by_tag["لغات"]["max_importance"] == 5
    assert tags["tags"][0]["tag"] == "لغات"
    categories = client.get("/v1/memory/categories",
                            headers=headers).json()["categories"]
    by_category = {row["category"]: row for row in categories}
    assert by_category["learning"]["count"] == 2
    assert by_category["learning"]["category_ar"] == "تعلم"
    assert by_category["learning"]["average_importance"] == 4.0
    assert by_category["work"]["count"] == 1
    stranger = _headers()
    assert client.get("/v1/memory/tags",
                      headers=stranger).json()["total"] == 0

def test_memory_context_preview_endpoint():
    headers = _headers()
    _create(headers, "لغة صابر", "بيتعلم إيطالي وروسي كل يوم " * 30,
            importance=5, pinned=True)
    _create(headers, "طبخ", "مكرونة بالصلصة والجبنة")
    body = client.get("/v1/memory/context",
                      params={"q": "الإيطالية"}, headers=headers).json()
    assert "لغة صابر" in body["context"]
    assert body["count"] >= 1 and body["estimated_tokens"] > 0
    assert body["memories"][0]["title"] == "لغة صابر"
    capped = client.get("/v1/memory/context",
                        params={"q": "الإيطالية", "max_chars": 200},
                        headers=headers).json()
    assert capped["truncated"] is True
    assert capped["chars"] <= 260
    empty = client.get("/v1/memory/context", headers=_headers()).json()
    assert empty["context"] == "" and empty["count"] == 0

def test_bulk_create_skip_duplicates_and_partial_errors():
    headers = _headers()
    _create(headers, "هدف السنة",
            "عايز أتعلم إيطالي وروسي وأتكلم بطلاقة قبل نهاية السنة")
    response = client.post("/v1/memory/bulk", headers=headers, json={
        "skip_duplicates": True,
        "items": [
            {"title": "هدف السنة",
             "content": "عايز أتعلم إيطالي وروسي وأتكلم بطلاقة قبل نهاية السنة"},
            {"title": "مشروع جديد", "content": "بناء NOVA على مراحل"},
            {"title": " ", "content": "عنوان فاضي"},
        ]})
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["created_count"] == 1
    assert body["skipped_count"] == 1
    assert body["skipped"][0]["reason"] == "duplicate"
    assert body["error_count"] == 1
    listed = client.get("/v1/memory", headers=headers).json()
    assert listed["total"] == 2
    too_many = client.post("/v1/memory/bulk", headers=headers, json={
        "items": [{"title": f"t{i}", "content": "c"} for i in range(21)]})
    assert too_many.status_code == 422

def test_pin_and_review_clear_staleness():
    headers = _headers()
    entry = _create(headers, "قديمة", "ملحوظة من زمان", importance=2)
    long_ago = datetime.now(timezone.utc) - timedelta(days=200)
    with SessionLocal() as db:
        row = db.get(MemoryEntry, entry["id"])
        row.updated_at = long_ago
        row.created_at = long_ago
        db.commit()
    fetched = client.get(f"/v1/memory/{entry['id']}",
                         headers=headers).json()
    assert fetched["is_stale"] is True and fetched["age_days"] >= 199
    reviewed = client.post(f"/v1/memory/{entry['id']}/review",
                           headers=headers)
    assert reviewed.status_code == 200
    assert reviewed.json()["is_stale"] is False
    assert reviewed.json()["reviewed_at"]
    stale = client.get("/v1/memory/stale", headers=headers).json()
    assert stale["count"] == 0
    pinned = client.post(f"/v1/memory/{entry['id']}/pin",
                         json={"pinned": True}, headers=headers).json()
    assert pinned["pinned"] is True
    unpinned = client.post(f"/v1/memory/{entry['id']}/pin",
                           json={"pinned": False}, headers=headers).json()
    assert unpinned["pinned"] is False
    stranger = _headers()
    assert client.post(f"/v1/memory/{entry['id']}/review", headers=stranger).status_code == 404
    assert client.post(f"/v1/memory/{entry['id']}/pin",
                       json={"pinned": True},
                       headers=stranger).status_code == 404

# ---------------------------------------------------------------------------
# Chat context, titles, conversation search/management (mocked provider)
# ---------------------------------------------------------------------------

def _stub_chat(monkeypatch, reply="رد جاهز", capture=None):
    async def stub_reply(messages, api_key=None, system_prompt=None):
        if capture is not None:
            capture.append({"messages": messages,
                            "system_prompt": system_prompt})
        return reply
    monkeypatch.setattr(settings, "ai_provider", "openai")
    monkeypatch.setattr("nova_api.routes.chat.generate_reply", stub_reply)
    return stub_reply

def test_chat_derives_title_and_reports_context(monkeypatch):
    capture = []
    _stub_chat(monkeypatch, capture=capture)
    headers = _headers()
    response = client.post("/v1/chat", headers=headers, json={
        "messages": [{"role": "user",
                      "content": "من فضلك عايز أتعلم إيطالي وروسي كل يوم"}]})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["title"] == "عايز أتعلم إيطالي وروسي كل يوم"
    assert body["context"]["included_messages"] == 1
    assert body["context"]["summarized_messages"] == 0
    assert body["context"]["memory_included"] is False
    listed = client.get("/v1/conversations", headers=headers).json()
    assert listed[0]["title"] == body["title"]
    assert listed[0]["message_count"] == 2
    assert listed[0]["last_role"] == "assistant"
    assert listed[0]["last_message_preview"] == "رد جاهز"
    explicit = client.post("/v1/chat", headers=headers, json={
        "title": "عنوان صريح",
        "messages": [{"role": "user", "content": "سؤال تاني خالص"}]})
    assert explicit.json()["title"] == "عنوان صريح"

def test_chat_memory_injection_can_be_disabled(monkeypatch):
    capture = []
    _stub_chat(monkeypatch, capture=capture)
    headers = _headers()
    _create(headers, "هدف صابر", "بيبني NOVA EXECUTOR على مراحل",
            importance=5, pinned=True)
    client.post("/v1/chat", headers=headers, json={
        "messages": [{"role": "user", "content": "إيه هدف مشروع NOVA؟"}]})
    assert "هدف صابر" in capture[-1]["system_prompt"]
    response = client.post("/v1/chat", headers=headers, json={
        "include_memory": False,
        "messages": [{"role": "user", "content": "إيه هدف مشروع NOVA؟"}]})
    assert capture[-1]["system_prompt"] is None
    assert response.json()["context"]["memory_included"] is False
    client.post("/v1/chat", headers=headers, json={
        "memory_limit": 0,
        "messages": [{"role": "user", "content": "إيه هدف مشروع NOVA؟"}]})
    assert capture[-1]["system_prompt"] is None

def test_chat_summarizes_long_stored_history(monkeypatch):
    from nova_api.models import ChatMessage, Conversation
    capture = []
    _stub_chat(monkeypatch, capture=capture)
    headers, email = _register()
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        conversation = Conversation(user_id=_user_id(email),
                                    title="محادثة طويلة", updated_at=now)
        db.add(conversation)
        db.flush()
        for i in range(40):
            db.add(ChatMessage(
                conversation_id=conversation.id,
                role="user" if i % 2 == 0 else "assistant",
                content=f"رسالة رقم {i} عن تعلم الإيطالية والروسية "
                        f"وهدفنا نتكلم بطلاقة قبل نهاية السنة",
                created_at=now + timedelta(seconds=i)))
        db.commit()
        conversation_id = conversation.id
    response = client.post("/v1/chat", headers=headers, json={
        "conversation_id": conversation_id, "context_messages": 4,
        "context_token_budget": 900,
        "messages": [{"role": "user",
                      "content": "إيه آخر حاجة اتفقنا عليها؟"}]})
    assert response.status_code == 200, response.text
    context = response.json()["context"]
    assert context["stored_messages"] == 41
    assert context["included_messages"] == 5  # 4 stored + new turn
    assert context["summarized_messages"] == 36
    sent = capture[-1]["messages"]
    assert sent[0]["role"] == "system"
    assert "Summary of earlier" in sent[0]["content"]
    assert sent[-1]["content"] == "إيه آخر حاجة اتفقنا عليها؟"
    preview = client.get(
        f"/v1/conversations/{conversation_id}/context",
        params={"context_messages": 4, "include_messages": True},
        headers=headers).json()
    assert preview["summary"]
    assert preview["context"]["summarized_messages"] >= 36
    assert len(preview["included"]) == 4

def test_chat_client_history_opt_in_and_validation(monkeypatch):
    capture = []
    _stub_chat(monkeypatch, capture=capture)
    headers = _headers()
    response = client.post("/v1/chat", headers=headers, json={
        "use_client_history": True,
        "messages": [
            {"role": "user", "content": "اسمي صابر وبنتعلم إيطالي"},
            {"role": "assistant", "content": "أهلا يا صابر"},
            {"role": "user", "content": "إيه اسمي؟"}]})
    assert response.status_code == 200, response.text
    assert [m["content"] for m in capture[-1]["messages"]] == [
        "اسمي صابر وبنتعلم إيطالي", "أهلا يا صابر", "إيه اسمي؟"]
    conversation_id = response.json()["conversation_id"]
    stored = client.get(f"/v1/conversations/{conversation_id}/messages",
                        headers=headers).json()
    assert [m["role"] for m in stored] == ["user", "assistant", "user", "assistant"]
    conflict = client.post("/v1/chat", headers=headers, json={
        "conversation_id": conversation_id, "use_client_history": True,
        "messages": [{"role": "user", "content": "سؤال"}]})
    assert conflict.status_code == 422
    blank = client.post("/v1/chat", headers=headers, json={
        "messages": [{"role": "user", "content": "   "}]})
    assert blank.status_code == 422
    bad_window = client.post("/v1/chat", headers=headers, json={
        "context_messages": 500,
        "messages": [{"role": "user", "content": "سؤال"}]})
    assert bad_window.status_code == 422

def test_chat_provider_error_headers(monkeypatch):
    from nova_api.services.llm import (
        AIProviderNotConfigured, AIProviderRateLimitError)
    headers = _headers()

    async def rate_limited(messages, api_key=None, system_prompt=None):
        raise AIProviderRateLimitError(
            "AI provider request failed with HTTP 429: rate limit.",
            category="rate_limit", retryable=True, status_code=429,
            retry_after=9)

    monkeypatch.setattr(settings, "ai_provider", "openai")
    monkeypatch.setattr("nova_api.routes.chat.generate_reply", rate_limited)
    response = client.post("/v1/chat", headers=headers, json={
        "messages": [{"role": "user", "content": "سؤال"}]})
    assert response.status_code == 502  # historical mapping preserved
    assert response.headers["x-nova-error-category"] == "rate_limit"
    assert response.headers["x-nova-error-retryable"] == "true"
    assert response.headers["retry-after"] == "9"

    async def not_configured(messages, api_key=None, system_prompt=None):
        raise AIProviderNotConfigured("No AI provider key is configured.")

    monkeypatch.setattr("nova_api.routes.chat.generate_reply", not_configured)
    response = client.post("/v1/chat", headers=headers, json={
        "messages": [{"role": "user", "content": "سؤال"}]})
    assert response.status_code == 503
    assert response.headers["x-nova-error-category"] == "not_configured"
    assert response.headers["x-nova-error-retryable"] == "false"

def test_conversation_management_and_search(monkeypatch):
    _stub_chat(monkeypatch)
    headers = _headers()
    created = client.post("/v1/conversations",
                          json={"title": "خطة الإيطالية"}, headers=headers)
    assert created.status_code == 201
    conversation_id = created.json()["id"]
    assert created.json()["message_count"] == 0
    chat = client.post("/v1/chat", headers=headers, json={
        "conversation_id": conversation_id,
        "messages": [{"role": "user",
                      "content": "هنذاكر في المدرسة 30 كلمة كل يوم"}]})
    assert chat.json()["title"] == "خطة الإيطالية"
    detail = client.get(f"/v1/conversations/{conversation_id}",
                        headers=headers).json()
    assert detail["message_count"] == 2 and detail["first_message_at"]
    renamed = client.patch(f"/v1/conversations/{conversation_id}",
                           json={"title": "  عنوان   جديد "},
                           headers=headers).json()
    assert renamed["title"] == "عنوان جديد"
    suggestion = client.post(
        f"/v1/conversations/{conversation_id}/title/suggest",
        json={"apply": True}, headers=headers).json()
    assert suggestion["applied"] is True
    assert "المدرسة" in suggestion["suggested_title"]
    assert suggestion["current_title"] == "عنوان جديد"
    found = client.get("/v1/conversations", params={"q": "المدرسه"},
                       headers=headers).json()
    assert [row["id"] for row in found] == [conversation_id]
    hits = client.get("/v1/conversations/search",
                      params={"q": "٣٠ كلمة"}, headers=headers).json()
    assert hits["total"] >= 1
    assert hits["hits"][0]["matched_in"] in {"title", "message"}
    assert any("30" in hit["snippet"] for hit in hits["hits"])
    stranger = _headers()
    assert client.get("/v1/conversations/search", params={"q": "المدرسة"},
                      headers=stranger).json()["total"] == 0
    assert client.patch(f"/v1/conversations/{conversation_id}",
                        json={"title": "سرقة"},
                        headers=stranger).status_code == 404

def test_conversation_messages_pagination_filters(monkeypatch):
    _stub_chat(monkeypatch, reply="رد المساعد عن الإيطالية")
    headers = _headers()
    first = client.post("/v1/chat", headers=headers, json={
        "messages": [{"role": "user", "content": "سؤال عن الإيطالية"}]})
    conversation_id = first.json()["conversation_id"]
    client.post("/v1/chat", headers=headers, json={
        "conversation_id": conversation_id,
        "messages": [{"role": "user", "content": "سؤال عن الروسية"}]})
    base = f"/v1/conversations/{conversation_id}/messages"
    users = client.get(base, params={"role": "user"},
                       headers=headers).json()
    assert len(users) == 2 and all(m["role"] == "user" for m in users)
    assert all(m["id"] for m in users)
    searched = client.get(base, params={"q": "الروسيه"},
                          headers=headers).json()
    assert len(searched) == 1
    assert "الروسية" in searched[0]["content"]
    desc = client.get(base, params={"order": "desc", "limit": 1},
                      headers=headers).json()
    assert desc[0]["role"] == "assistant"
    page = client.get(base, params={"limit": 2, "offset": 2},
                      headers=headers).json()
    assert len(page) == 2

def test_chat_provider_status_endpoint_hides_key(monkeypatch):
    monkeypatch.setattr(settings, "ai_provider", "openai")
    monkeypatch.setattr(settings, "ai_api_key", "sk-super-secret-value")
    monkeypatch.setattr(settings, "ai_base_url",
                        "https://provider.example/v1")
    response = client.get("/v1/chat/provider", headers=_headers())
    assert response.status_code == 200
    assert response.json()["configured"] is True
    assert response.json()["endpoint_host"] == "provider.example"
    assert "super-secret" not in response.text
    assert client.get("/v1/chat/provider").status_code == 401
