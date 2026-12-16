"""Quick Reply system: instant stored replies for repeated requests.

Repeated short requests (greetings, status, help, thanks, ...) should
not wait for a full AI call.  This module detects the intent of a short
message in Arabic or English, answers from bilingual templates, lets
each owner store their own templates, and caches rendered replies in a
bounded in-process cache with a TTL.

Privacy: request text is never stored.  The cache key is a SHA-256 of
the normalized text plus the owner id, audit events carry intent and
counts only, and speed statistics keep timings, never content.
"""
from __future__ import annotations

import hashlib
import re
import threading
import time
from collections import OrderedDict
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from nova_api.models import QuickReplyTemplate, User
from nova_api.services.memory import detect_language, normalize_text, tokenize

MAX_TEXT_CHARS = 2000
CACHE_MAX_ENTRIES = 512
CACHE_TTL_SECONDS = 300
MAX_TEMPLATES_PER_USER = 100
MAX_KEYWORDS = 20
SPEED_SAMPLES_KEPT = 200


class QuickReplyError(ValueError):
    """Raised for invalid template or request payloads."""


# ---------------------------------------------------------------------------
# Built-in intents and bilingual templates
# ---------------------------------------------------------------------------
# intent -> keywords (matched normalized, Arabic folded), ar reply, en reply.
# Replies may use {name} only; rendering never evaluates code.
BUILTIN_INTENTS: dict[str, dict] = {
    "greeting": {
        "keywords": ("سلام", "السلام", "اهلا", "مرحبا", "صباح", "مساء",
                     "hello", "hi", "hey", "good morning", "good evening"),
        "ar": "أهلاً بيك! أنا جاهز، قولّي تحب نشتغل على إيه؟",
        "en": "Hello! I am ready — what would you like to work on?",
    },
    "thanks": {
        "keywords": ("شكرا", "متشكر", "تسلم", "thanks", "thank you", "thx"),
        "ar": "العفو، في خدمتك دايماً. لو محتاج حاجة تانية قولّي.",
        "en": "You are welcome. Tell me if you need anything else.",
    },
    "status": {
        "keywords": ("الحاله", "حاله النظام", "عامل ايه", "اخبارك",
                     "status", "health", "how are you", "system status"),
        "ar": "النظام شغال. افتح قسم الرادار عشان تشوف حالة الخادم "
              "والمهام والطابور بالتفصيل.",
        "en": "The system is up. Open the Radar section for server, "
              "task and queue health in detail.",
    },
    "help": {
        "keywords": ("مساعده", "ساعدني", "تقدر تعمل ايه", "القدرات",
                     "help", "abilities", "what can you do"),
        "ar": "أقدر أساعدك في المحادثة والذاكرة والمهام والأدوات "
              "والوكلاء والتخفي والرادار. اكتب طلبك وأنا أبدأ.",
        "en": "I can help with chat, memory, tasks, tools, agents, "
              "stealth and radar. Write your request and I will start.",
    },
    "goodbye": {
        "keywords": ("مع السلامه", "باي", "اشوفك", "goodbye", "bye",
                     "see you"),
        "ar": "مع السلامة، هستناك لما ترجع.",
        "en": "Goodbye — I will be here when you return.",
    },
    "confirm": {
        "keywords": ("تمام", "موافق", "اوك", "حاضر", "ok", "okay",
                     "yes", "agree", "confirmed"),
        "ar": "تمام، اتسجلت موافقتك.",
        "en": "Done, your confirmation is recorded.",
    },
    "continue": {
        "keywords": ("كمل", "استمر", "تابع", "continue", "keep going",
                     "go on"),
        "ar": "مكمل على طول بنفس الخطة.",
        "en": "Continuing with the same plan.",
    },
    "report": {
        "keywords": ("التقرير", "ابعت التقرير", "الارقام", "report",
                     "send the report", "numbers"),
        "ar": "التقرير بيتبعت بالأرقام: ملفات وسطور واختبارات وأكبر ملف.",
        "en": "The report is sent with numbers: files, lines, tests "
              "and the largest file.",
    },
}

# Shortcut prefixes: an exact short command maps straight to an intent.
SHORTCUTS: dict[str, str] = {
    "abilities": "help",
    "status": "status",
    "health": "status",
    "help": "help",
    "مساعده": "help",
    "الحاله": "status",
    "كمل": "continue",
    "تمام": "confirm",
}


def _keyword_score(keyword: str, normalized: str, tokens: list[str]) -> int:
    """Exact phrase beats token hit beats prefix hit."""
    kw = normalize_text(keyword).strip()
    if not kw:
        return 0
    if " " in kw and kw in normalized:
        return 3
    if kw in tokens:
        return 2
    kw_tokens = tokenize(kw)
    if kw_tokens and all(any(tok.startswith(kt) or kt.startswith(tok)
                             for tok in tokens) for kt in kw_tokens):
        return 1
    return 0


def detect_intent(text: str,
                  extra_keywords: dict[str, list[str]] | None = None,
                  ) -> dict:
    """Fast intent detection; returns intent, confidence and language."""
    raw = (text or "").strip()
    if not raw:
        raise QuickReplyError("text is required")
    if len(raw) > MAX_TEXT_CHARS:
        raise QuickReplyError(f"text exceeds {MAX_TEXT_CHARS} characters")
    normalized = normalize_text(raw).strip(" .!؟?،,")
    language = detect_language(raw)
    if normalized in SHORTCUTS:
        return {"intent": SHORTCUTS[normalized], "confidence": 1.0,
                "language": language, "shortcut": True,
                "matched": [normalized]}
    tokens = tokenize(raw)
    catalog = {name: list(spec["keywords"])
               for name, spec in BUILTIN_INTENTS.items()}
    for intent, keywords in (extra_keywords or {}).items():
        catalog.setdefault(intent, []).extend(keywords)
    best_intent, best_score, best_matched = None, 0, []
    for intent, keywords in catalog.items():
        score, matched = 0, []
        for keyword in keywords:
            hit = _keyword_score(keyword, normalized, tokens)
            if hit:
                score += hit
                matched.append(keyword)
        if score > best_score:
            best_intent, best_score, best_matched = intent, score, matched
    if best_intent is None:
        return {"intent": "unknown", "confidence": 0.0,
                "language": language, "shortcut": False, "matched": []}
    confidence = min(0.99, 0.55 + 0.15 * best_score)
    return {"intent": best_intent, "confidence": round(confidence, 2),
            "language": language, "shortcut": False,
            "matched": best_matched[:5]}


def render_template(body: str, name: str = "") -> str:
    """Render {name} only; every other brace stays literal text."""
    safe_name = re.sub(r"[^\w \u0600-\u06FF-]", "", name or "")[:60].strip()
    return body.replace("{name}", safe_name or "").replace("  ", " ").strip()


# ---------------------------------------------------------------------------
# Bounded TTL cache (rendered replies) and speed statistics
# ---------------------------------------------------------------------------
class ReplyCache:
    """Thread-safe LRU cache with TTL; keys are hashes, never raw text."""

    def __init__(self, max_entries: int = CACHE_MAX_ENTRIES,
                 ttl_seconds: int = CACHE_TTL_SECONDS):
        self.max_entries = max_entries
        self.ttl_seconds = ttl_seconds
        self._store: OrderedDict[str, tuple[float, dict]] = OrderedDict()
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    @staticmethod
    def key(user_id: str, normalized_text: str, language: str) -> str:
        digest = hashlib.sha256(
            f"{user_id}\0{language}\0{normalized_text}".encode()).hexdigest()
        return digest

    def get(self, key: str) -> dict | None:
        now = time.monotonic()
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                self.misses += 1
                return None
            stored_at, value = entry
            if now - stored_at > self.ttl_seconds:
                del self._store[key]
                self.misses += 1
                return None
            self._store.move_to_end(key)
            self.hits += 1
            return dict(value)

    def put(self, key: str, value: dict) -> None:
        with self._lock:
            self._store[key] = (time.monotonic(), dict(value))
            self._store.move_to_end(key)
            while len(self._store) > self.max_entries:
                self._store.popitem(last=False)

    def clear_user(self, user_id: str) -> int:
        """Drop every entry; keys are hashes so scope is whole-cache."""
        with self._lock:
            removed = len(self._store)
            self._store.clear()
            return removed

    def stats(self) -> dict:
        with self._lock:
            total = self.hits + self.misses
            return {
                "entries": len(self._store),
                "max_entries": self.max_entries,
                "ttl_seconds": self.ttl_seconds,
                "hits": self.hits,
                "misses": self.misses,
                "hit_rate_percent": round(100 * self.hits / total, 1)
                if total else 0.0,
            }


CACHE = ReplyCache()

_SPEED: dict[str, list[float]] = {}
_SPEED_LOCK = threading.Lock()


def record_speed(user_id: str, duration_ms: float) -> None:
    with _SPEED_LOCK:
        samples = _SPEED.setdefault(user_id, [])
        samples.append(round(duration_ms, 3))
        del samples[:-SPEED_SAMPLES_KEPT]


def speed_stats(user_id: str) -> dict:
    with _SPEED_LOCK:
        samples = sorted(_SPEED.get(user_id, []))
    if not samples:
        return {"samples": 0, "avg_ms": 0.0, "p50_ms": 0.0,
                "p95_ms": 0.0, "max_ms": 0.0}
    def pct(p: float) -> float:
        index = min(len(samples) - 1, int(p * len(samples)))
        return samples[index]
    return {
        "samples": len(samples),
        "avg_ms": round(sum(samples) / len(samples), 3),
        "p50_ms": pct(0.50),
        "p95_ms": pct(0.95),
        "max_ms": samples[-1],
    }


# ---------------------------------------------------------------------------
# Owner templates (persisted) and the reply pipeline
# ---------------------------------------------------------------------------
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,59}$")


def validate_template(payload: dict) -> dict:
    slug = str(payload.get("slug") or "").strip().lower()
    if not _SLUG_RE.match(slug):
        raise QuickReplyError("slug must be 2-60 chars of a-z, 0-9, _ or -")
    intent = str(payload.get("intent") or slug).strip().lower()[:60]
    language = str(payload.get("language") or "ar").strip().lower()
    if language not in ("ar", "en"):
        raise QuickReplyError("language must be ar or en")
    title = str(payload.get("title") or "").strip()[:160]
    body = str(payload.get("body") or "").strip()
    if not title or not body:
        raise QuickReplyError("title and body are required")
    if len(body) > 2000:
        raise QuickReplyError("body exceeds 2000 characters")
    keywords = payload.get("keywords") or []
    if not isinstance(keywords, list) or len(keywords) > MAX_KEYWORDS:
        raise QuickReplyError(f"keywords must be a list of at most "
                              f"{MAX_KEYWORDS} items")
    clean_keywords = []
    for keyword in keywords:
        word = str(keyword).strip()[:80]
        if word:
            clean_keywords.append(word)
    if not clean_keywords:
        raise QuickReplyError("at least one keyword is required")
    return {"slug": slug, "intent": intent, "language": language,
            "title": title, "body": body, "keywords": clean_keywords,
            "enabled": bool(payload.get("enabled", True))}


def _public(row: QuickReplyTemplate) -> dict:
    return {
        "id": row.id, "slug": row.slug, "intent": row.intent,
        "language": row.language, "title": row.title, "body": row.body,
        "keywords": list(row.keywords or []),
        "enabled": bool(row.enabled), "hits": row.hits,
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
    }


def list_templates(db: Session, user: User) -> list[dict]:
    rows = db.scalars(
        select(QuickReplyTemplate)
        .where(QuickReplyTemplate.user_id == user.id)
        .order_by(QuickReplyTemplate.slug)).all()
    return [_public(row) for row in rows]


def save_template(db: Session, user: User, payload: dict) -> dict:
    data = validate_template(payload)
    row = db.scalar(select(QuickReplyTemplate).where(
        QuickReplyTemplate.user_id == user.id,
        QuickReplyTemplate.slug == data["slug"]))
    now = datetime.now(timezone.utc)
    if row is None:
        count = len(list_templates(db, user))
        if count >= MAX_TEMPLATES_PER_USER:
            raise QuickReplyError(
                f"template limit reached ({MAX_TEMPLATES_PER_USER})")
        row = QuickReplyTemplate(user_id=user.id, **data)
        db.add(row)
    else:
        for field, value in data.items():
            setattr(row, field, value)
        row.updated_at = now
    db.commit()
    db.refresh(row)
    CACHE.clear_user(user.id)
    return _public(row)


def delete_template(db: Session, user: User, slug: str) -> bool:
    row = db.scalar(select(QuickReplyTemplate).where(
        QuickReplyTemplate.user_id == user.id,
        QuickReplyTemplate.slug == slug))
    if row is None:
        return False
    db.delete(row)
    db.commit()
    CACHE.clear_user(user.id)
    return True


def builtin_catalog() -> list[dict]:
    return [{
        "intent": name,
        "keywords": list(spec["keywords"]),
        "reply_ar": spec["ar"],
        "reply_en": spec["en"],
    } for name, spec in sorted(BUILTIN_INTENTS.items())]


def quick_reply(db: Session, user: User, text: str,
                name: str = "") -> dict:
    """Detect intent and answer instantly; unknown falls through to AI."""
    started = time.perf_counter()
    rows = db.scalars(select(QuickReplyTemplate).where(
        QuickReplyTemplate.user_id == user.id,
        QuickReplyTemplate.enabled.is_(True))).all()
    extra: dict[str, list[str]] = {}
    by_intent: dict[str, QuickReplyTemplate] = {}
    for row in rows:
        extra.setdefault(row.intent, []).extend(row.keywords or [])
        by_intent.setdefault(row.intent, row)
    detected = detect_intent(text, extra)
    language = "ar" if detected["language"] in ("ar", "mixed") else "en"
    cache_key = CACHE.key(user.id, normalize_text(text).strip(), language)
    cached = CACHE.get(cache_key)
    if cached is not None:
        cached["cached"] = True
        cached["duration_ms"] = round(
            (time.perf_counter() - started) * 1000, 3)
        record_speed(user.id, cached["duration_ms"])
        return cached
    intent = detected["intent"]
    reply, source = None, "none"
    row = by_intent.get(intent)
    if row is not None and row.language == language:
        reply, source = render_template(row.body, name), "template"
        row.hits = (row.hits or 0) + 1
        db.commit()
    elif intent in BUILTIN_INTENTS:
        reply = render_template(BUILTIN_INTENTS[intent][language], name)
        source = "builtin"
    result = {
        "intent": intent,
        "confidence": detected["confidence"],
        "language": language,
        "shortcut": detected["shortcut"],
        "matched": detected["matched"],
        "reply": reply,
        "source": source,
        "needs_ai": reply is None,
        "cached": False,
    }
    if reply is not None:
        CACHE.put(cache_key, result)
    result["duration_ms"] = round((time.perf_counter() - started) * 1000, 3)
    record_speed(user.id, result["duration_ms"])
    return result


def stats(db: Session, user: User) -> dict:
    templates = list_templates(db, user)
    return {
        "builtin_intents": len(BUILTIN_INTENTS),
        "shortcuts": len(SHORTCUTS),
        "templates": len(templates),
        "template_hits": sum(t["hits"] for t in templates),
        "cache": CACHE.stats(),
        "speed": speed_stats(user.id),
    }
