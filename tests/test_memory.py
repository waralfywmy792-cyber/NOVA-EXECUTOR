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
