"""Long-term memory: per-user notes with classification and ranked search.

Beyond plain CRUD this service provides, all strictly scoped to one user:

* Arabic-aware normalization (diacritics, tatweel, ة/ه, ي/ى, hamza forms,
  Arabic-Indic digits, Latin accents) shared by search, classification,
  related-memory scoring and duplicate detection.
* Automatic classification into a category (Arabic + English keywords)
  with a confidence score, detected language and suggested tags.
* Ranked search: phrase/title/tag/content term weights, prefix matching
  for Arabic morphology, pinned/importance/recency boosts.
* Related memories and a relation graph (shared rare terms, shared tags,
  same category), possible-duplicate detection, stale-memory detection,
  and a context summary (counts, categories, top tags, duplicates, stale).
"""
from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from nova_api.models import MemoryEntry

MAX_TITLE = 160
MAX_CONTENT = 8000
MAX_TAGS = 12
_SCAN_LIMIT = 2000  # rows examined for search/summary/graph per user
DEFAULT_STALE_DAYS = 90
DUPLICATE_THRESHOLD = 0.55


class MemoryError(ValueError):
    pass


# ---------------------------------------------------------------------------
# Normalization / tokenization
# ---------------------------------------------------------------------------

_DIACRITICS = re.compile(r"[ً-ٰٟـ]")  # harakat, superscript alef, tatweel
_FOLD = str.maketrans({
    "أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا",  # hamza/madda alefs -> alef
    "ة": "ه", "ى": "ي", "ؤ": "و", "ئ": "ي",  # ة->ه, ى->ي, ؤ->و, ئ->ي
    **{chr(0x660 + i): str(i) for i in range(10)},   # ٠١٢٣٤٥٦٧٨٩
    **{chr(0x6F0 + i): str(i) for i in range(10)},   # ۰۱۲۳۴۵۶۷۸۹
})

_STOPWORDS = frozenset(_DIACRITICS.sub("", word).translate(_FOLD) for word in (
    # Arabic function words (stored pre-normalization for readability)
    "في", "من", "إلى", "على", "أن", "إن", "ما", "لا", "هو", "هي", "كان",
    "مع", "عن", "بعد", "قبل", "عند", "لدى", "هذا", "هذه", "ذلك", "التي",
    "الذي", "أو", "ثم", "قد", "لقد", "يكون", "كل", "أي", "غير", "بين",
    "لدى", "ذو", "ذات", "نحو", "لدى", "كي", "حتى", "إذا", "لو", "لم", "لن",
    # English function words
    "the", "and", "for", "with", "that", "this", "from", "are", "was",
    "were", "will", "would", "can", "could", "has", "have", "had", "not",
    "but", "all", "any", "its", "it", "in", "on", "of", "to", "a", "an",
    "is", "be", "or", "at", "by", "as", "my", "me", "we", "you", "he",
    "she", "they", "them", "his", "her", "our", "your",
))


def normalize_text(text: str) -> str:
    """Fold Arabic/Latin variants so equivalent spellings compare equal."""
    text = _DIACRITICS.sub("", (text or "").casefold()).translate(_FOLD)
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def tokenize(text: str) -> list[str]:
    """Normalized word/number tokens (single letters dropped, digits kept)."""
    return [token for token in re.findall(r"[^\W_]+", normalize_text(text),
                                          flags=re.UNICODE)
            if len(token) >= 2 or token.isdigit()]


def significant_terms(text: str) -> set[str]:
    """Tokens minus stopwords; the vocabulary used for scoring/similarity."""
    return {token for token in tokenize(text) if token not in _STOPWORDS}


def detect_language(text: str) -> str:
    """``ar`` / ``en`` / ``mixed`` / ``unknown`` from letter counts."""
    arabic = sum(1 for ch in text or "" if "؀" <= ch <= "ۿ")
    latin = sum(1 for ch in text or "" if ch.isascii() and ch.isalpha())
    if not arabic and not latin:
        return "unknown"
    if arabic and latin:
        ratio = arabic / (arabic + latin)
        if 0.25 < ratio < 0.75:
            return "mixed"
        return "ar" if ratio >= 0.75 else "en"
    return "ar" if arabic else "en"


# ---------------------------------------------------------------------------
# Automatic classification
# ---------------------------------------------------------------------------

# Category -> (Arabic label, keywords).  Keywords are matched normalized,
# as token prefixes, so "تعلم" also hits "التعلم"/"يتعلم" via variants below.
CATEGORIES: dict[str, tuple[str, tuple[str, ...]]] = {
    "learning": ("تعلم", (
        "تعلم", "يتعلم", "درس", "دروس", "لغه", "ايطالي", "روسي", "انجليزي",
        "مذاكره", "كورس", "دوره", "جامعه", "مدرسه", "امتحان", "كلمات",
        "learn", "learning", "lesson", "language", "italian", "russian",
        "english", "course", "study", "exam", "school", "vocabulary",
    )),
    "work": ("عمل", (
        "شغل", "عمل", "وظيفه", "مدير", "اجتماع", "مشروع", "عميل", "راتب",
        "مكتب", "شركه",
        "work", "job", "meeting", "project", "client", "salary", "office",
        "company", "manager", "deadline",
    )),
    "technology": ("تقنية", (
        "كود", "برمج", "بايثون", "لينكس", "تيرمينال", "سيرفر", "تطبيق",
        "موقع", "حاسوب", "كمبيوتر", "هاتف", "موبايل", "ذكاء اصطناعي",
        "code", "python", "linux", "terminal", "server", "app", "website",
        "computer", "phone", "software", "api", "database",
    )),
    "health": ("صحة", (
        "صحه", "طبيب", "دكتور", "دواء", "مرض", "نوم", "رياضه", "تمرين",
        "اكل", "وزن", "صداع", "مستشفي",
        "health", "doctor", "medicine", "sleep", "exercise", "gym",
        "weight", "diet", "hospital", "pain",
    )),
    "finance": ("مال", (
        "فلوس", "مال", "بنك", "دفع", "سعر", "شراء", "بيع", "ميزانيه",
        "دين", "قرض", "فاتوره", "يورو", "جنيه",
        "money", "bank", "pay", "price", "buy", "sell", "budget", "debt",
        "loan", "invoice", "euro", "cost",
    )),
    "travel": ("سفر", (
        "سفر", "رحله", "طيران", "طائره", "فندق", "حجز", "تاشيره", "جواز",
        "مدينه", "اجازه",
        "travel", "trip", "flight", "hotel", "booking", "visa", "passport",
        "holiday", "vacation", "city",
    )),
    "family": ("عائلة", (
        "عائله", "اسره", "امي", "ابي", "اخي", "اختي", "ابني", "ابنتي",
        "زوجتي", "اولاد",
        "family", "mother", "father", "brother", "sister", "son",
        "daughter", "wife", "children", "kids",
    )),
    "preferences": ("تفضيلات", (
        "احب", "افضل", "يعجبني", "اكره", "مفضل", "ذوق", "اغنيه", "موسيقي",
        "فيلم", "راب",
        "like", "love", "prefer", "favorite", "favourite", "hate", "music",
        "song", "movie", "rap",
    )),
    "goals": ("أهداف", (
        "هدف", "اهداف", "خطه", "مستقبل", "حلم", "طموح", "اريد ان اصبح",
        "goal", "goals", "plan", "future", "dream", "ambition", "target",
    )),
    "personal": ("شخصي", (
        "اسمي", "عمري", "ميلاد", "عنواني", "رقمي", "شخصي", "مزاج",
        "my name", "birthday", "address", "personal", "mood", "age",
    )),
}
CATEGORY_LABELS_AR = {key: label for key, (label, _) in CATEGORIES.items()}
CATEGORY_LABELS_AR["general"] = "عام"


def _token_variants(token: str) -> set[str]:
    variants = {token}
    for prefix in ("وال", "بال", "ال", "و", "ف", "ب", "ل", "ي", "ت", "ن"):
        if token.startswith(prefix) and len(token) > len(prefix) + 2:
            variants.add(token[len(prefix):])
    return variants


def _keyword_hits(keywords, tokens: list[str], normalized: str) -> list[str]:
    hits = []
    variants = set()
    for token in tokens:
        variants |= _token_variants(token)
    for keyword in keywords:
        folded = normalize_text(keyword)
        if " " in folded:
            if folded in normalized:
                hits.append(keyword)
        elif any(variant.startswith(folded) for variant in variants):
            hits.append(keyword)
    return hits


def classify_memory(title: str, content: str, tags=None) -> dict:
    """Classify one memory: category, confidence, language, suggested tags.

    Title hits weigh double, explicit tags weigh triple (a tag naming a
    category or one of its keywords is a strong signal).
    """
    tags = [str(tag).strip().lower() for tag in (tags or []) if str(tag).strip()]
    title_tokens, content_tokens = tokenize(title), tokenize(content)
    normalized = normalize_text(f"{title} {content}")
    scores: dict[str, float] = {}
    matched: dict[str, list[str]] = {}
    for category, (_, keywords) in CATEGORIES.items():
        score = 0.0
        hits = _keyword_hits(keywords, title_tokens, normalize_text(title))
        score += 2.0 * len(hits)
        content_hits = _keyword_hits(keywords, content_tokens, normalized)
        score += 1.0 * len([hit for hit in content_hits if hit not in hits])
        matched[category] = sorted(set(hits) | set(content_hits))
        for tag in tags:
            if normalize_text(tag) == category or _keyword_hits(
                    keywords, tokenize(tag), normalize_text(tag)):
                score += 3.0
        if score:
            scores[category] = score
    if scores:
        ranked = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
        category, top = ranked[0]
        runner_up = ranked[1][1] if len(ranked) > 1 else 0.0
        confidence = round(top / (top + runner_up + 1.0), 3)
    else:
        category, confidence, ranked = "general", 0.0, []
    suggested = [category] if category != "general" else []
    for keyword in matched.get(category, []):
        tag = normalize_text(keyword).replace(" ", "-")
        if tag and tag not in suggested and tag not in tags:
            suggested.append(tag)
    return {
        "category": category,
        "category_ar": CATEGORY_LABELS_AR[category],
        "confidence": confidence,
        "scores": dict(ranked),
        "matched_keywords": matched.get(category, []),
        "language": detect_language(f"{title} {content}"),
        "suggested_tags": suggested[:6],
    }


# ---------------------------------------------------------------------------
# CRUD (original contract, plus classification in the public view)
# ---------------------------------------------------------------------------

def _clean_tags(tags) -> list[str]:
    cleaned = []
    for tag in tags or []:
        value = str(tag).strip().lower()[:40]
        if value and value not in cleaned:
            cleaned.append(value)
    if len(cleaned) > MAX_TAGS:
        raise MemoryError(f"at most {MAX_TAGS} tags")
    return cleaned


def public(entry: MemoryEntry) -> dict:
    classification = classify_memory(entry.title, entry.content, entry.tags)
    return {
        "id": entry.id,
        "title": entry.title,
        "content": entry.content,
        "tags": entry.tags or [],
        "importance": entry.importance,
        "pinned": bool(entry.pinned),
        "category": classification["category"],
        "category_ar": classification["category_ar"],
        "category_confidence": classification["confidence"],
        "language": classification["language"],
        "suggested_tags": classification["suggested_tags"],
        "created_at": entry.created_at.isoformat(),
        "updated_at": entry.updated_at.isoformat(),
    }


def _validate(title: str, content: str, importance) -> tuple[str, str, int]:
    title = (title or "").strip()
    content = (content or "").strip()
    if not title or len(title) > MAX_TITLE:
        raise MemoryError("title is required (max 160 characters)")
    if not content or len(content) > MAX_CONTENT:
        raise MemoryError("content is required (max 8000 characters)")
    if not 1 <= int(importance) <= 5:
        raise MemoryError("importance must be between 1 and 5")
    return title, content, int(importance)


def create_memory(db: Session, user_id: str, title: str, content: str,
                  tags=None, importance: int = 3,
                  pinned: bool = False) -> MemoryEntry:
    title, content, importance = _validate(title, content, importance)
    cleaned = _clean_tags(tags)
    if not cleaned:
        # No tags supplied: persist the automatic classification as tags so
        # the memory is findable by category from day one.
        cleaned = _clean_tags(
            classify_memory(title, content)["suggested_tags"][:4])
    entry = MemoryEntry(
        user_id=user_id, title=title, content=content,
        tags=cleaned, importance=importance, pinned=bool(pinned),
    )
    db.add(entry)
    db.commit()
    db.refresh(entry)
    return entry


def _user_rows(db: Session, user_id: str,
               limit: int = _SCAN_LIMIT) -> list[MemoryEntry]:
    """The user's memories, newest first.  Every read goes through here
    (or an explicit user filter) so isolation cannot be bypassed."""
    return db.scalars(
        select(MemoryEntry)
        .where(MemoryEntry.user_id == user_id)
        .order_by(MemoryEntry.updated_at.desc())
        .limit(limit)
    ).all()


def get_memory(db: Session, user_id: str,
               entry_id: str) -> MemoryEntry | None:
    return db.scalar(select(MemoryEntry).where(
        MemoryEntry.id == entry_id, MemoryEntry.user_id == user_id
    ))


def update_memory(db: Session, entry: MemoryEntry, **fields) -> MemoryEntry:
    if "title" in fields and fields["title"] is not None:
        title = str(fields["title"]).strip()
        if not title or len(title) > MAX_TITLE:
            raise MemoryError("title is required (max 160 characters)")
        entry.title = title
    if "content" in fields and fields["content"] is not None:
        content = str(fields["content"]).strip()
        if not content or len(content) > MAX_CONTENT:
            raise MemoryError("content is required (max 8000 characters)")
        entry.content = content
    if "tags" in fields and fields["tags"] is not None:
        entry.tags = _clean_tags(fields["tags"])
    if "importance" in fields and fields["importance"] is not None:
        if not 1 <= int(fields["importance"]) <= 5:
            raise MemoryError("importance must be between 1 and 5")
        entry.importance = int(fields["importance"])
    if "pinned" in fields and fields["pinned"] is not None:
        entry.pinned = bool(fields["pinned"])
    entry.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(entry)
    return entry


def delete_memory(db: Session, entry: MemoryEntry) -> None:
    db.delete(entry)
    db.commit()


# ---------------------------------------------------------------------------
# Ranked search
# ---------------------------------------------------------------------------

def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _age_days(entry: MemoryEntry, now: datetime) -> float:
    updated = _aware(entry.updated_at) or now
    return max(0.0, (now - updated).total_seconds() / 86400)


def _term_weight(term: str, tokens: set[str]) -> float:
    """1.0 for an exact token, 0.5 for a prefix (Arabic morphology)."""
    if term in tokens:
        return 1.0
    for prefix in ("وال", "ال"):
        if term.startswith(prefix) and term[len(prefix):] in tokens:
            return 1.0
    if len(term) >= 3 and any(token.startswith(term) for token in tokens):
        return 0.5
    if len(term) >= 4 and any(term.startswith(token) and len(token) >= 3
                              for token in tokens):
        return 0.5
    return 0.0


def _expanded(tokens) -> set[str]:
    """Tokens plus ال/وال-stripped forms, so ايطاليه matches الايطاليه."""
    expanded = set(tokens)
    for token in tokens:
        for prefix in ("وال", "ال"):
            if token.startswith(prefix) and len(token) > len(prefix) + 2:
                expanded.add(token[len(prefix):])
    return expanded


def _score_entry(entry: MemoryEntry, query_terms: list[str],
                 normalized_query: str, now: datetime) -> tuple[float, list[str]]:
    title_tokens = _expanded(tokenize(entry.title))
    content_tokens = _expanded(tokenize(entry.content))
    tag_tokens = set()
    for tag in entry.tags or []:
        tag_tokens |= _expanded(tokenize(tag))
    score, matched = 0.0, []
    if normalized_query and len(normalized_query) >= 3:
        if normalized_query in normalize_text(entry.title):
            score += 10.0
        elif normalized_query in normalize_text(entry.content):
            # Smaller than a tag hit: title/tag matches outrank content.
            score += 2.0
    for term in query_terms:
        weight = (3.0 * _term_weight(term, title_tokens)
                  + 4.0 * _term_weight(term, tag_tokens)
                  + 1.5 * _term_weight(term, content_tokens))
        if weight:
            matched.append(term)
            score += weight
    if matched:
        # Tie-break boosts only apply to real matches, so an unmatched
        # pinned memory never outranks (or joins) actual results.
        score += 1.0 if entry.pinned else 0.0
        score += 0.2 * int(entry.importance or 0)
        score += 1.0 / (1.0 + _age_days(entry, now) / 30.0)
    return round(score, 3), matched


def search_memories(db: Session, user_id: str, query: str = "",
                    limit: int = 50, category: str = "",
                    tag: str = "") -> list[dict]:
    """Ranked, normalization-aware search over the user's own memories.

    Returns public dicts enriched with ``score`` and ``matched_terms``.
    An empty query returns everything ranked by pinned/importance/recency.
    """
    rows = _user_rows(db, user_id)
    now = datetime.now(timezone.utc)
    query_terms = list(dict.fromkeys(tokenize(query)))
    normalized_query = normalize_text(query).strip()
    wanted_tag = normalize_text(tag).strip()
    results = []
    for entry in rows:
        view = public(entry)
        if category and view["category"] != category.strip().lower():
            continue
        if wanted_tag and wanted_tag not in {
                normalize_text(item) for item in (entry.tags or [])}:
            continue
        if query_terms:
            score, matched = _score_entry(
                entry, query_terms, normalized_query, now)
            if not matched:
                continue
        else:
            score = round((2.0 if entry.pinned else 0.0)
                          + 0.4 * int(entry.importance or 0)
                          + 1.0 / (1.0 + _age_days(entry, now) / 30.0), 3)
            matched = []
        view["score"] = score
        view["matched_terms"] = matched
        results.append(view)
    results.sort(key=lambda view: (
        -view["score"], -int(view["importance"] or 0), view["title"]))
    return results[:max(1, min(limit, 200))]


def list_memories(db: Session, user_id: str, query: str = "",
                  tag: str = "", limit: int = 50) -> list[MemoryEntry]:
    """Original list contract; ``query`` now uses the ranked search."""
    if query.strip() or tag.strip():
        hits = search_memories(db, user_id, query=query, tag=tag, limit=limit)
        by_id = {entry.id: entry for entry in _user_rows(db, user_id)}
        return [by_id[hit["id"]] for hit in hits if hit["id"] in by_id]
    rows = _user_rows(db, user_id, limit=max(1, min(limit, 200)) * 4)
    rows.sort(key=lambda entry: (
        not entry.pinned, -int(entry.importance or 0),
        -(_aware(entry.updated_at).timestamp() if entry.updated_at else 0)))
    return rows[:max(1, min(limit, 200))]


def relevant_memories(db: Session, user_id: str, query: str = "",
                      limit: int = 8) -> list[MemoryEntry]:
    """Memories most relevant to ``query`` (pinned/importance/recency
    ranking when the query matches nothing)."""
    hits = search_memories(db, user_id, query=query, limit=limit)
    if not hits and query.strip():
        hits = search_memories(db, user_id, query="", limit=limit)
    by_id = {entry.id: entry for entry in _user_rows(db, user_id)}
    return [by_id[hit["id"]] for hit in hits if hit["id"] in by_id]


def context_block(db: Session, user_id: str, query: str = "",
                  limit: int = 8) -> str:
    """Compact memory summary for injecting into an AI prompt."""
    rows = relevant_memories(db, user_id, query=query, limit=limit)
    if not rows:
        return ""
    lines = []
    for row in rows:
        category = classify_memory(row.title, row.content, row.tags)["category"]
        pin = "📌 " if row.pinned else ""
        lines.append(f"- {pin}[{category}] {row.title}: {row.content[:300]}")
    return (
        "Long-term memory about this user (use it when relevant, "
        "do not invent beyond it):\n" + "\n".join(lines)
    )


# ---------------------------------------------------------------------------
# Related memories, relation graph, duplicates, stale
# ---------------------------------------------------------------------------

def _entry_terms(entry: MemoryEntry) -> set[str]:
    return significant_terms(
        f"{entry.title} {entry.content} {' '.join(entry.tags or [])}")


def _similarity(left_terms: set[str], right_terms: set[str]) -> float:
    if not left_terms or not right_terms:
        return 0.0
    return len(left_terms & right_terms) / len(left_terms | right_terms)


def related_memories(db: Session, user_id: str, entry: MemoryEntry,
                     limit: int = 6) -> list[dict]:
    """Memories related to ``entry`` by shared rare terms/tags/category.

    Rare shared terms weigh more (inverse document frequency over the
    user's own memories), so generic overlap does not dominate.
    """
    rows = [row for row in _user_rows(db, user_id) if row.id != entry.id]
    own_terms = _entry_terms(entry)
    own_tags = {normalize_text(tag) for tag in (entry.tags or [])}
    own_category = classify_memory(
        entry.title, entry.content, entry.tags)["category"]
    document_frequency = Counter()
    terms_by_id = {}
    for row in rows + [entry]:
        terms = _entry_terms(row)
        terms_by_id[row.id] = terms
        document_frequency.update(terms)
    total = len(rows) + 1
    results = []
    for row in rows:
        shared = own_terms & terms_by_id[row.id]
        score = sum(math.log(1 + total / document_frequency[term])
                    for term in shared)
        shared_tags = sorted(own_tags & {
            normalize_text(tag) for tag in (row.tags or [])})
        score += 3.0 * len(shared_tags)
        category = classify_memory(row.title, row.content, row.tags)["category"]
        same_category = category == own_category and category != "general"
        if same_category:
            score += 1.5
        if score <= 0:
            continue
        view = public(row)
        view.update({
            "score": round(score, 3),
            "shared_terms": sorted(shared)[:12],
            "shared_tags": shared_tags,
            "same_category": same_category,
            "reasons": (
                ([f"shared tags: {', '.join(shared_tags)}"]
                 if shared_tags else [])
                + ([f"same category: {category}"] if same_category else [])
                + ([f"shared terms: {', '.join(sorted(shared)[:6])}"]
                   if shared else [])
            ),
        })
        results.append(view)
    results.sort(key=lambda view: (-view["score"], view["title"]))
    return results[:max(1, min(limit, 50))]


def memory_graph(db: Session, user_id: str, limit: int = 50,
                 min_score: float = 2.0) -> dict:
    """Relation graph over the user's most important/recent memories."""
    rows = _user_rows(db, user_id)
    rows.sort(key=lambda entry: (
        not entry.pinned, -int(entry.importance or 0),
        -(_aware(entry.updated_at).timestamp() if entry.updated_at else 0)))
    rows = rows[:max(1, min(limit, 200))]
    nodes, terms_by_id, tags_by_id = [], {}, {}
    for entry in rows:
        view = public(entry)
        nodes.append({
            "id": entry.id, "title": entry.title,
            "category": view["category"], "category_ar": view["category_ar"],
            "tags": entry.tags or [], "pinned": bool(entry.pinned),
            "importance": entry.importance,
        })
        terms_by_id[entry.id] = _entry_terms(entry)
        tags_by_id[entry.id] = {normalize_text(tag)
                                for tag in (entry.tags or [])}
    edges = []
    for i, left in enumerate(rows):
        for right in rows[i + 1:]:
            shared_terms = terms_by_id[left.id] & terms_by_id[right.id]
            shared_tags = tags_by_id[left.id] & tags_by_id[right.id]
            score = len(shared_terms) + 3.0 * len(shared_tags)
            if score >= min_score:
                edges.append({
                    "source": left.id, "target": right.id,
                    "score": round(float(score), 3),
                    "shared_terms": sorted(shared_terms)[:12],
                    "shared_tags": sorted(shared_tags),
                })
    edges.sort(key=lambda edge: -edge["score"])
    return {"nodes": nodes, "edges": edges[:500],
            "node_count": len(nodes), "edge_count": min(len(edges), 500)}


def find_duplicates(db: Session, user_id: str,
                    threshold: float = DUPLICATE_THRESHOLD,
                    limit: int = 50) -> list[dict]:
    """Pairs of the user's memories that look like duplicates (Jaccard
    similarity over significant terms, title similarity as a tiebreak)."""
    rows = _user_rows(db, user_id)
    terms = {row.id: _entry_terms(row) for row in rows}
    titles = {row.id: significant_terms(row.title) for row in rows}
    pairs = []
    for i, left in enumerate(rows):
        for right in rows[i + 1:]:
            similarity = _similarity(terms[left.id], terms[right.id])
            title_similarity = _similarity(titles[left.id], titles[right.id])
            combined = round(0.75 * similarity + 0.25 * title_similarity, 3)
            if combined < threshold:
                continue
            keep, drop = (left, right) if (
                (left.pinned, int(left.importance or 0),
                 _aware(left.updated_at) or datetime.min.replace(
                     tzinfo=timezone.utc))
                >= (right.pinned, int(right.importance or 0),
                    _aware(right.updated_at) or datetime.min.replace(
                        tzinfo=timezone.utc))) else (right, left)
            pairs.append({
                "similarity": combined,
                "term_similarity": round(similarity, 3),
                "title_similarity": round(title_similarity, 3),
                "shared_terms": sorted(terms[left.id] & terms[right.id])[:12],
                "memories": [public(left), public(right)],
                "keep_id": keep.id,
                "review_id": drop.id,
                "recommendation": "Likely duplicates: keep the pinned / "
                                  "more important / newer one and review "
                                  "the other before deleting.",
            })
    pairs.sort(key=lambda pair: -pair["similarity"])
    return pairs[:max(1, min(limit, 200))]


def duplicate_candidates(db: Session, user_id: str, title: str,
                         content: str, exclude_id: str = "",
                         threshold: float = DUPLICATE_THRESHOLD) -> list[dict]:
    """Existing memories that a (new) title/content would duplicate."""
    candidate_terms = significant_terms(f"{title} {content}")
    results = []
    for row in _user_rows(db, user_id):
        if row.id == exclude_id:
            continue
        similarity = _similarity(candidate_terms, _entry_terms(row))
        if similarity >= threshold:
            results.append({
                "id": row.id, "title": row.title,
                "similarity": round(similarity, 3),
            })
    results.sort(key=lambda item: -item["similarity"])
    return results[:10]


def stale_memories(db: Session, user_id: str,
                   days: int = DEFAULT_STALE_DAYS,
                   limit: int = 50) -> list[dict]:
    """Unpinned, low/medium-importance memories untouched for ``days``."""
    now = datetime.now(timezone.utc)
    results = []
    for entry in _user_rows(db, user_id):
        age = _age_days(entry, now)
        if entry.pinned or int(entry.importance or 0) > 3 or age < days:
            continue
        view = public(entry)
        view.update({
            "age_days": round(age, 1),
            "reason": f"Not updated for {int(age)} days, not pinned, "
                      f"importance {entry.importance}/5.",
        })
        results.append(view)
    results.sort(key=lambda view: -view["age_days"])
    return results[:max(1, min(limit, 200))]


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------

def memory_summary(db: Session, user_id: str,
                   stale_days: int = DEFAULT_STALE_DAYS) -> dict:
    """Context summary: totals, categories, top tags, languages,
    importance spread, recent memories, duplicates and stale items."""
    rows = _user_rows(db, user_id)
    now = datetime.now(timezone.utc)
    categories: Counter = Counter()
    languages: Counter = Counter()
    tag_counts: Counter = Counter()
    importance_counts: Counter = Counter()
    for entry in rows:
        classification = classify_memory(entry.title, entry.content,
                                         entry.tags)
        categories[classification["category"]] += 1
        languages[classification["language"]] += 1
        tag_counts.update(normalize_text(tag) for tag in (entry.tags or []))
        importance_counts[int(entry.importance or 0)] += 1
    pinned = sum(1 for entry in rows if entry.pinned)
    top_tags = [{"tag": tag, "count": count}
                for tag, count in tag_counts.most_common(10)]
    category_rows = [{
        "category": category,
        "category_ar": CATEGORY_LABELS_AR.get(category, category),
        "count": count,
    } for category, count in categories.most_common()]
    duplicates = find_duplicates(db, user_id, limit=5)
    stale = stale_memories(db, user_id, days=stale_days, limit=5)
    recent = [public(entry) for entry in
              sorted(rows, key=lambda entry: _aware(entry.updated_at)
                     or datetime.min.replace(tzinfo=timezone.utc),
                     reverse=True)[:5]]
    if rows:
        top_category = category_rows[0]
        text = (
            f"عندك {len(rows)} ذكرى محفوظة ({pinned} مثبّتة). "
            f"أكبر تصنيف: {top_category['category_ar']} "
            f"({top_category['count']})."
            + (f" أكثر وسوم مستخدمة: "
               f"{', '.join(item['tag'] for item in top_tags[:5])}."
               if top_tags else "")
            + (f" فيه {len(duplicates)} زوج تكرار محتمل محتاج مراجعة."
               if duplicates else "")
            + (f" و{len(stale)} ذكرى قديمة من أكتر من {stale_days} يوم."
               if stale else "")
        )
    else:
        text = "لسه مفيش ذكريات محفوظة."
    return {
        "total": len(rows),
        "total_memories": len(rows),
        "count": len(rows),
        "pinned": pinned,
        "pinned_count": pinned,
        "summary": text,
        "text": text,
        "overview": text,
        "categories": category_rows,
        "category_counts": dict(categories),
        "top_tags": top_tags,
        "tags": top_tags,
        "tag_count": len(tag_counts),
        "languages": dict(languages),
        "importance_distribution": {
            str(level): importance_counts.get(level, 0)
            for level in range(1, 6)},
        "average_importance": round(
            sum(int(entry.importance or 0) for entry in rows) / len(rows), 2)
        if rows else 0.0,
        "recent": recent,
        "possible_duplicates": duplicates,
        "duplicate_count": len(duplicates),
        "stale": stale,
        "stale_count": len(stale),
        "stale_days": stale_days,
        "generated_at": now.isoformat(),
    }

def keyword_cloud(db: Session, user_id: str,
                  limit: int = 30) -> list[dict]:
    """Frequent significant terms by document count (memories per
    term, not raw occurrences, so one long note cannot dominate)."""
    rows = _user_rows(db, user_id)
    document_counts: Counter = Counter()
    for entry in rows:
        document_counts.update(_entry_terms(entry))
    ranked = sorted(document_counts.items(), key=lambda i: (-i[1], i[0]))
    return [{"keyword": term, "memories": count, "share":
             round(count / len(rows), 3) if rows else 0.0}
            for term, count in ranked[:max(1, min(limit, 100))]]


def review_priority(entry: MemoryEntry,
                    now: datetime | None = None) -> dict:
    """Review urgency from age/importance/pinned: pinned or
    importance-5 memories score near zero (already curated)."""
    moment = now or datetime.now(timezone.utc)
    age = _age_days(entry, moment)
    score = min(50.0, age / 2.0)
    score += (5 - int(entry.importance or 3)) * 8.0
    if entry.pinned:
        score -= 40.0
    if not (entry.tags or []):
        score += 5.0
    score = round(max(0.0, score), 2)
    band = "high" if score >= 60 else "normal" if score >= 30 else "low"
    return {"score": score, "band": band, "age_days": round(age, 1),
            "pinned": bool(entry.pinned), "importance": int(entry.importance or 0)}
