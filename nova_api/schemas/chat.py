"""Chat and conversation schemas.

Backward compatibility rules for this module:

* ``ChatRequest.messages`` / ``conversation_id`` and the three original
  ``ChatResponse`` fields keep their exact meaning.
* Every new request field is optional with a default that reproduces the
  previous behaviour (19 stored context messages, memory injection on,
  client-supplied history ignored when a stored conversation is used).
* New response fields are additive and optional, so older clients that
  only read ``reply`` / ``model`` / ``conversation_id`` keep working.
"""
import re
import unicodedata
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

MAX_MESSAGE_CHARS = 4000
MAX_REQUEST_MESSAGES = 20
MAX_REQUEST_CHARS = 24_000
MAX_TITLE_CHARS = 120
DEFAULT_CONTEXT_MESSAGES = 19
MAX_CONTEXT_MESSAGES = 60
DEFAULT_CONTEXT_TOKEN_BUDGET = 6000
MAX_CONTEXT_TOKEN_BUDGET = 32_000
DEFAULT_MEMORY_LIMIT = 8
MAX_MEMORY_LIMIT = 20

Role = Literal["user", "assistant"]


def _clean_title(value: str | None) -> str | None:
    """Strip/collapse a conversation title; reject empty or control text."""
    if value is None:
        return None
    cleaned = " ".join(str(value).split())
    if not cleaned:
        raise ValueError("title must not be empty")
    if any(ord(char) < 32 for char in cleaned):
        raise ValueError("title must not contain control characters")
    return cleaned[:MAX_TITLE_CHARS]


class ChatMessage(BaseModel):
    role: Role
    content: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)

    @field_validator("content")
    @classmethod
    def _content_not_blank(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("content must not contain NUL bytes")
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("content must not be blank")
        return cleaned


class ChatRequest(BaseModel):
    messages: list[ChatMessage] = Field(
        min_length=1, max_length=MAX_REQUEST_MESSAGES)
    conversation_id: UUID | None = None
    # Optional title for a *new* conversation (ignored for stored ones,
    # whose title only changes through the rename endpoint).
    title: str | None = Field(default=None, max_length=MAX_TITLE_CHARS)
    # How many recent stored messages to send verbatim to the provider.
    # Older messages are folded into a local extractive summary instead
    # of being silently dropped (see ``summarize_context``).
    context_messages: int = Field(
        default=DEFAULT_CONTEXT_MESSAGES, ge=1, le=MAX_CONTEXT_MESSAGES)
    # Approximate token ceiling for the history sent to the provider.
    context_token_budget: int = Field(
        default=DEFAULT_CONTEXT_TOKEN_BUDGET,
        ge=256, le=MAX_CONTEXT_TOKEN_BUDGET)
    summarize_context: bool = True
    # Long-term memory injection into the system prompt.
    include_memory: bool = True
    memory_limit: int = Field(
        default=DEFAULT_MEMORY_LIMIT, ge=0, le=MAX_MEMORY_LIMIT)
    # Opt-in only: for a new conversation, treat ``messages`` as real
    # history (persisted as-is).  The default keeps the historical
    # behaviour where only the last user message is used, so a client
    # can never forge assistant turns into a stored conversation.
    use_client_history: bool = False

    @field_validator("title")
    @classmethod
    def _title_clean(cls, value: str | None) -> str | None:
        return _clean_title(value)

    @model_validator(mode="after")
    def _bounded_total(self) -> "ChatRequest":
        total = sum(len(message.content) for message in self.messages)
        if total > MAX_REQUEST_CHARS:
            raise ValueError(
                f"messages exceed {MAX_REQUEST_CHARS} characters in total")
        if self.use_client_history and self.conversation_id is not None:
            raise ValueError(
                "use_client_history cannot be combined with conversation_id; "
                "stored history is the source of truth")
        return self


class ChatContextInfo(BaseModel):
    """How the provider context for one reply was assembled."""

    stored_messages: int = 0          # messages available before trimming
    included_messages: int = 0        # messages sent verbatim
    summarized_messages: int = 0      # older messages folded into summary
    dropped_messages: int = 0         # older messages neither sent nor summed
    estimated_tokens: int = 0         # heuristic estimate for sent history
    token_budget: int = DEFAULT_CONTEXT_TOKEN_BUDGET
    truncated: bool = False           # a single message had to be cut
    memory_included: bool = False
    memory_chars: int = 0


class ChatResponse(BaseModel):
    reply: str
    model: str
    conversation_id: UUID
    title: str | None = None
    context: ChatContextInfo | None = None


class ConversationSummary(BaseModel):
    id: UUID
    title: str
    updated_at: str
    created_at: str | None = None
    message_count: int | None = None
    last_role: Role | None = None
    last_message_preview: str | None = None


class ConversationMessage(BaseModel):
    role: Role
    content: str
    created_at: str
    id: UUID | None = None


class ConversationCreateRequest(BaseModel):
    """Create an empty conversation, optionally with an explicit title."""

    title: str | None = Field(default=None, max_length=MAX_TITLE_CHARS)

    @field_validator("title")
    @classmethod
    def _title_clean(cls, value: str | None) -> str | None:
        return _clean_title(value)


class ConversationRenameRequest(BaseModel):
    title: str = Field(min_length=1, max_length=MAX_TITLE_CHARS)

    @field_validator("title")
    @classmethod
    def _title_clean(cls, value: str) -> str:
        cleaned = _clean_title(value)
        assert cleaned is not None  # min_length + _clean_title guarantee it
        return cleaned


class TitleSuggestionRequest(BaseModel):
    # When true, the suggested title is also saved as the new title.
    apply: bool = False
    max_length: int = Field(default=60, ge=10, le=MAX_TITLE_CHARS)


class TitleSuggestionResponse(BaseModel):
    conversation_id: UUID
    current_title: str
    suggested_title: str
    applied: bool = False
    based_on_messages: int = 0


class ConversationSearchHit(BaseModel):
    conversation_id: UUID
    title: str
    matched_in: Literal["title", "message"]
    role: Role | None = None
    snippet: str
    created_at: str | None = None
    updated_at: str


class ContextPreviewResponse(BaseModel):
    """The context window a chat call would send, without calling AI."""

    conversation_id: UUID
    title: str
    context: ChatContextInfo
    summary: str | None = None
    included: list[ConversationMessage] = Field(default_factory=list)
    memory_context: str | None = None


# ---------------------------------------------------------------------------
# Conversation management: duplicate, export, truncate, bulk delete, stats.
# ---------------------------------------------------------------------------

MAX_BULK_CONVERSATIONS = 50
MAX_DUPLICATE_MESSAGES = 500


class ConversationDuplicateRequest(BaseModel):
    """Copy a conversation (bounded) under a new title."""

    title: str | None = Field(default=None, max_length=MAX_TITLE_CHARS)
    max_messages: int = Field(
        default=MAX_DUPLICATE_MESSAGES, ge=1, le=MAX_DUPLICATE_MESSAGES)
    # Copy only the most recent turns instead of the oldest ones.
    latest_only: bool = False

    @field_validator("title")
    @classmethod
    def _title_clean(cls, value: str | None) -> str | None:
        return _clean_title(value)


class ConversationDuplicateResponse(BaseModel):
    id: UUID
    source_conversation_id: UUID
    title: str
    copied_messages: int
    source_messages: int
    truncated: bool = False


class ConversationTruncateRequest(BaseModel):
    """Keep only the newest ``keep_last`` messages of a conversation."""

    keep_last: int = Field(ge=0, le=10_000)


class ConversationTruncateResponse(BaseModel):
    conversation_id: UUID
    kept_messages: int
    removed_messages: int


class BulkConversationDeleteRequest(BaseModel):
    conversation_ids: list[UUID] = Field(
        min_length=1, max_length=MAX_BULK_CONVERSATIONS)

    @field_validator("conversation_ids")
    @classmethod
    def _unique_ids(cls, value: list[UUID]) -> list[UUID]:
        # Duplicates would double-count deletions; keep first occurrence.
        seen: set[UUID] = set()
        unique = []
        for item in value:
            if item not in seen:
                seen.add(item)
                unique.append(item)
        return unique


class BulkConversationDeleteResponse(BaseModel):
    deleted: int
    not_found: int
    deleted_ids: list[UUID] = Field(default_factory=list)


class ConversationStatsResponse(BaseModel):
    """Per-user conversation aggregates (counts and sizes, no bodies)."""

    total_conversations: int = 0
    empty_conversations: int = 0
    total_messages: int = 0
    user_messages: int = 0
    assistant_messages: int = 0
    total_chars: int = 0
    average_messages_per_conversation: float = 0.0
    average_message_chars: float = 0.0
    longest_conversation_messages: int = 0
    conversations_last_7_days: int = 0
    messages_last_7_days: int = 0
    last_activity_at: str | None = None


class ConversationExportMessage(BaseModel):
    role: Role
    content: str
    created_at: str | None = None


class ConversationExportResponse(BaseModel):
    conversation_id: UUID
    title: str
    format: Literal["json", "markdown"] = "json"
    exported_at: str
    message_count: int
    redacted: bool = False
    messages: list[ConversationExportMessage] = Field(default_factory=list)
    markdown: str | None = None


# ---------------------------------------------------------------------------
# Conversation analytics: pure text helpers shared by the digest, title
# candidates and activity endpoints.  Everything here is deterministic and
# local (no provider call): Arabic-aware normalization, keyword/question/
# action-item extraction, an extractive summary, tone and length stats,
# contact-info redaction for exports, and per-day activity buckets.
# ---------------------------------------------------------------------------

_AR_DIACRITICS = re.compile(r"[ً-ٰٟـ]")
_AR_FOLD = str.maketrans({
    "أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا",
    "ة": "ه", "ى": "ي", "ؤ": "و", "ئ": "ي",
    **{chr(0x660 + i): str(i) for i in range(10)},
    **{chr(0x6F0 + i): str(i) for i in range(10)},
})

_ANALYTICS_STOPWORDS = frozenset(
    _AR_DIACRITICS.sub("", word).translate(_AR_FOLD) for word in (
        "في", "من", "إلى", "على", "أن", "إن", "ما", "لا", "هو", "هي",
        "كان", "مع", "عن", "بعد", "قبل", "عند", "هذا", "هذه", "ذلك",
        "التي", "الذي", "أو", "ثم", "قد", "كل", "أي", "بين", "حتى",
        "إذا", "لو", "لم", "لن", "أنا", "انت", "أنت", "نحن", "هم",
        "the", "and", "for", "with", "that", "this", "from", "are",
        "was", "were", "will", "would", "can", "could", "has", "have",
        "had", "not", "but", "all", "any", "its", "in", "on", "of",
        "to", "a", "an", "is", "be", "or", "at", "by", "as", "my",
        "me", "we", "you", "he", "she", "they", "them", "his", "her",
        "our", "your", "it", "i", "do", "does", "did", "so", "if",
    ))


def normalize_for_search(text: str) -> str:
    """Fold Arabic/Latin variants so equivalent spellings compare equal."""
    folded = _AR_DIACRITICS.sub("", (text or "").casefold()).translate(
        _AR_FOLD)
    decomposed = unicodedata.normalize("NFKD", folded)
    return "".join(ch for ch in decomposed
                   if not unicodedata.combining(ch))


def word_tokens(text: str) -> list[str]:
    """Normalized word/number tokens (single letters dropped)."""
    return [token for token in re.findall(
        r"[^\W_]+", normalize_for_search(text), flags=re.UNICODE)
        if len(token) >= 2 or token.isdigit()]


def significant_tokens(text: str) -> list[str]:
    """Tokens minus Arabic/English stopwords, order preserved."""
    return [token for token in word_tokens(text)
            if token not in _ANALYTICS_STOPWORDS]


def extract_keywords(texts, limit: int = 10,
                     min_length: int = 3) -> list[dict]:
    """Most frequent significant terms across ``texts`` with shares.

    Ties break alphabetically so results are stable between calls.
    ``share`` is the fraction of all significant tokens the term covers.
    """
    counts: Counter = Counter()
    total = 0
    for text in texts or []:
        tokens = [token for token in significant_tokens(str(text or ""))
                  if len(token) >= min_length or token.isdigit()]
        counts.update(tokens)
        total += len(tokens)
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return [{
        "keyword": keyword,
        "count": count,
        "share": round(count / total, 4) if total else 0.0,
    } for keyword, count in ranked[:max(1, min(limit, 50))]]


_SENTENCE_SPLIT = re.compile(r"(?<=[.!؟?。])\s+|\n+")


def split_sentences(text: str) -> list[str]:
    """Split text into trimmed sentences (Arabic ؟ included)."""
    pieces = _SENTENCE_SPLIT.split(str(text or "").strip())
    return [piece.strip() for piece in pieces if piece and piece.strip()]


_QUESTION_STARTERS = (
    "هل", "ماذا", "ما هو", "ما هي", "كيف", "لماذا", "متى", "أين",
    "من هو", "كم", "أي", "what", "how", "why", "when", "where",
    "who", "which", "can you", "could you", "is it", "are there",
)


def extract_questions(messages, limit: int = 10) -> list[dict]:
    """Questions asked in a conversation, oldest first, de-duplicated.

    A sentence counts as a question when it ends with ?/؟ or starts with
    a known Arabic/English question starter.  Only user turns are read,
    because assistant questions are usually clarifications, not asks.
    """
    found, seen = [], set()
    for message in messages or []:
        if message.get("role") != "user":
            continue
        for sentence in split_sentences(message.get("content", "")):
            lowered = sentence.casefold()
            is_question = sentence.rstrip().endswith(("?", "؟")) or any(
                lowered.startswith(starter)
                for starter in _QUESTION_STARTERS)
            key = normalize_for_search(sentence)
            if is_question and key not in seen:
                seen.add(key)
                found.append({"question": sentence[:300],
                              "created_at": message.get("created_at")})
                if len(found) >= max(1, min(limit, 50)):
                    return found
    return found


_ACTION_MARKERS = (
    "لازم", "يجب", "محتاج", "عايزك", "اعمل", "ابعت", "راجع", "جهز",
    "اكتب", "ابحث", "todo", "to do", "please", "remember to",
    "don't forget", "do not forget", "make sure", "need to",
    "have to", "must", "should", "action:", "task:",
)


def extract_action_items(messages, limit: int = 10) -> list[dict]:
    """Sentences that read like tasks/requests, from either role.

    Marker-based and deliberately conservative: a sentence must contain
    an obligation/request marker (لازم، يجب، please, must, todo ...)
    after normalization, so plain statements are not reported as tasks.
    """
    found, seen = [], set()
    markers = [normalize_for_search(marker) for marker in _ACTION_MARKERS]
    for message in messages or []:
        for sentence in split_sentences(message.get("content", "")):
            normalized = normalize_for_search(sentence)
            hit = next((marker for marker in markers
                        if marker in normalized), None)
            if hit is None or normalized in seen:
                continue
            seen.add(normalized)
            found.append({
                "text": sentence[:300],
                "role": message.get("role"),
                "marker": hit,
                "created_at": message.get("created_at"),
            })
            if len(found) >= max(1, min(limit, 50)):
                return found
    return found


_TONE_LEXICON = {
    "positive": (
        "ممتاز", "رائع", "جميل", "شكرا", "تمام", "حلو", "سعيد", "نجاح",
        "great", "excellent", "thanks", "thank", "good", "happy",
        "perfect", "awesome", "love",
    ),
    "negative": (
        "مشكله", "خطا", "فشل", "سيئ", "زعلان", "صعب", "خطر", "عطل",
        "problem", "error", "failed", "failure", "bad", "broken",
        "wrong", "difficult", "danger",
    ),
    "urgent": (
        "عاجل", "بسرعه", "فورا", "حالا", "ضروري", "الان",
        "urgent", "asap", "immediately", "now", "quickly", "deadline",
    ),
}


def tone_profile(texts) -> dict:
    """Lexicon tone counts (positive/negative/urgent) plus a label.

    The label is the strongest signal, ``mixed`` when positive and
    negative are within one hit of each other, else ``neutral``.
    """
    joined = normalize_for_search(" ".join(
        str(text or "") for text in texts or []))
    counts = {}
    for tone, words in _TONE_LEXICON.items():
        counts[tone] = sum(
            joined.count(normalize_for_search(word)) for word in words)
    positive, negative, urgent = (counts["positive"], counts["negative"],
                                  counts["urgent"])
    if urgent >= 2 and urgent >= positive and urgent >= negative:
        label = "urgent"
    elif positive and negative and abs(positive - negative) <= 1:
        label = "mixed"
    elif positive > negative:
        label = "positive"
    elif negative > positive:
        label = "negative"
    else:
        label = "neutral"
    return {**counts, "label": label}


def message_length_stats(messages) -> dict:
    """Character/word length aggregates split by role."""
    by_role: dict[str, dict] = {}
    all_lengths, all_words = [], []
    for message in messages or []:
        content = str(message.get("content") or "")
        role = message.get("role") or "user"
        bucket = by_role.setdefault(
            role, {"messages": 0, "chars": 0, "words": 0})
        bucket["messages"] += 1
        bucket["chars"] += len(content)
        bucket["words"] += len(content.split())
        all_lengths.append(len(content))
        all_words.append(len(content.split()))
    for bucket in by_role.values():
        count = bucket["messages"] or 1
        bucket["average_chars"] = round(bucket["chars"] / count, 2)
        bucket["average_words"] = round(bucket["words"] / count, 2)
    total = len(all_lengths)
    return {
        "total_messages": total,
        "total_chars": sum(all_lengths),
        "total_words": sum(all_words),
        "average_chars": round(sum(all_lengths) / total, 2) if total else 0.0,
        "average_words": round(sum(all_words) / total, 2) if total else 0.0,
        "longest_message_chars": max(all_lengths, default=0),
        "shortest_message_chars": min(all_lengths, default=0),
        "by_role": by_role,
    }


def extractive_summary(messages, max_sentences: int = 3) -> str:
    """Pick the sentences covering the conversation's top keywords.

    Sentences score by how many distinct top keywords they contain
    (user sentences get a small boost: the ask matters most); the
    winners are returned in their original order as one paragraph.
    """
    texts = [str(message.get("content") or "") for message in messages or []]
    keywords = {item["keyword"]
                for item in extract_keywords(texts, limit=12)}
    if not keywords:
        return ""
    scored = []
    position = 0
    for message in messages or []:
        for sentence in split_sentences(message.get("content", "")):
            terms = set(significant_tokens(sentence))
            score = len(terms & keywords)
            if message.get("role") == "user":
                score += 0.5
            if score > 0 and len(sentence) >= 12:
                scored.append((position, score, sentence))
            position += 1
    if not scored:
        return ""
    winners = sorted(scored, key=lambda item: (-item[1], item[0]))[
        :max(1, min(max_sentences, 10))]
    winners.sort(key=lambda item: item[0])
    return " ".join(sentence for _, _, sentence in winners)[:2000]


def conversation_digest_data(messages, keyword_limit: int = 10) -> dict:
    """Full local digest of one conversation (no provider call)."""
    rows = list(messages or [])
    texts = [str(row.get("content") or "") for row in rows]
    stats = message_length_stats(rows)
    questions = extract_questions(rows)
    actions = extract_action_items(rows)
    timestamps = [row.get("created_at") for row in rows
                  if row.get("created_at")]
    return {
        "message_count": len(rows),
        "user_messages": sum(1 for row in rows if row.get("role") == "user"),
        "assistant_messages": sum(
            1 for row in rows if row.get("role") == "assistant"),
        "total_chars": stats["total_chars"],
        "total_words": stats["total_words"],
        "average_message_chars": stats["average_chars"],
        "longest_message_chars": stats["longest_message_chars"],
        "keywords": extract_keywords(texts, limit=keyword_limit),
        "questions": questions,
        "question_count": len(questions),
        "action_items": actions,
        "action_item_count": len(actions),
        "tone": tone_profile(texts),
        "summary": extractive_summary(rows),
        "first_message_at": min(timestamps) if timestamps else None,
        "last_message_at": max(timestamps) if timestamps else None,
        "length_by_role": stats["by_role"],
    }


def title_candidates(messages, limit: int = 5,
                     max_length: int = 60) -> list[str]:
    """Alternative titles derived locally from the first user turns.

    Candidates: the first user sentence, its first clause, the top
    keywords joined, and the first question without its question mark.
    De-duplicated after normalization, each capped at ``max_length``.
    """
    cap = max(10, min(max_length, MAX_TITLE_CHARS))
    rows = list(messages or [])
    user_texts = [str(row.get("content") or "") for row in rows
                  if row.get("role") == "user"]
    candidates: list[str] = []

    def add(value: str) -> None:
        cleaned = " ".join(str(value or "").split()).strip(" .؟?")
        if len(cleaned) > cap:
            cleaned = cleaned[:cap].rsplit(" ", 1)[0].strip()
        if cleaned and normalize_for_search(cleaned) not in {
                normalize_for_search(item) for item in candidates}:
            candidates.append(cleaned)

    if user_texts:
        sentences = split_sentences(user_texts[0])
        if sentences:
            add(sentences[0])
            clause = re.split(r"[,،;:]", sentences[0])[0]
            add(clause)
    questions = extract_questions(rows, limit=1)
    if questions:
        add(questions[0]["question"])
    keywords = extract_keywords(
        [str(row.get("content") or "") for row in rows], limit=4)
    if len(keywords) >= 2:
        add(" · ".join(item["keyword"] for item in keywords[:3]))
    if len(user_texts) > 1:
        sentences = split_sentences(user_texts[1])
        if sentences:
            add(sentences[0])
    return candidates[:max(1, min(limit, 10))]


def activity_buckets(timestamps, days: int = 14,
                     now: datetime | None = None) -> list[dict]:
    """Per-day message counts for the last ``days`` days (UTC, zero-filled).

    Naive timestamps are treated as UTC, matching how rows are stored.
    Days are returned oldest first with their weekday name.
    """
    window = max(1, min(days, 90))
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    today = moment.date()
    counts: Counter = Counter()
    for stamp in timestamps or []:
        if stamp is None:
            continue
        if isinstance(stamp, str):
            try:
                stamp = datetime.fromisoformat(stamp)
            except ValueError:
                continue
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        counts[stamp.date()] += 1
    buckets = []
    for offset in range(window - 1, -1, -1):
        day = today - timedelta(days=offset)
        buckets.append({
            "date": day.isoformat(),
            "weekday": day.strftime("%A"),
            "count": counts.get(day, 0),
        })
    return buckets


def hourly_activity(timestamps) -> list[dict]:
    """Message counts per UTC hour (0-23, zero-filled)."""
    counts: Counter = Counter()
    for stamp in timestamps or []:
        if stamp is None:
            continue
        if isinstance(stamp, str):
            try:
                stamp = datetime.fromisoformat(stamp)
            except ValueError:
                continue
        counts[stamp.hour] += 1
    return [{"hour": hour, "count": counts.get(hour, 0)}
            for hour in range(24)]


_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?\d[\s-]?){9,15}(?!\d)")
_SECRET_RE = re.compile(
    r"(?i)\b(?:sk|pk|api|key|token|secret|password|bearer)[-_ ]?"
    r"[A-Za-z0-9][A-Za-z0-9_\-]{7,}\b")
_LONG_TOKEN_RE = re.compile(r"\b[A-Za-z0-9_\-]{40,}\b")


def redact_contact_info(text: str) -> str:
    """Mask emails, phone numbers and key-shaped tokens in exports."""
    cleaned = _EMAIL_RE.sub("[email redacted]", str(text or ""))
    cleaned = _SECRET_RE.sub("[secret redacted]", cleaned)
    cleaned = _LONG_TOKEN_RE.sub("[token redacted]", cleaned)
    cleaned = _PHONE_RE.sub("[phone redacted]", cleaned)
    return cleaned


def render_markdown_export(title: str, messages, redact: bool = False,
                           include_timestamps: bool = True) -> str:
    """Render a conversation as a markdown document (export format)."""
    lines = [f"# {title or 'Conversation'}", ""]
    for message in messages or []:
        speaker = "User" if message.get("role") == "user" else "NOVA"
        stamp = message.get("created_at") if include_timestamps else None
        heading = f"## {speaker}" + (f" — {stamp}" if stamp else "")
        content = str(message.get("content") or "")
        if redact:
            content = redact_contact_info(content)
        lines += [heading, "", content, ""]
    return "\n".join(lines).rstrip() + "\n"


def score_text_match(text: str, query: str) -> dict:
    """Explain how ``query`` matches ``text`` (phrase + term coverage)."""
    normalized_text = normalize_for_search(text)
    normalized_query = normalize_for_search(query).strip()
    terms = list(dict.fromkeys(word_tokens(query)))
    matched = [term for term in terms if term in normalized_text]
    phrase = bool(normalized_query) and normalized_query in normalized_text
    coverage = round(len(matched) / len(terms), 3) if terms else 0.0
    score = round((3.0 if phrase else 0.0) + 2.0 * coverage
                  + 0.1 * len(matched), 3)
    return {
        "score": score,
        "phrase_match": phrase,
        "matched_terms": matched,
        "missing_terms": [term for term in terms if term not in matched],
        "coverage": coverage,
    }


class KeywordStat(BaseModel):
    keyword: str
    count: int
    share: float = 0.0


class ConversationDigestResponse(BaseModel):
    conversation_id: UUID
    title: str
    message_count: int = 0
    user_messages: int = 0
    assistant_messages: int = 0
    total_chars: int = 0
    total_words: int = 0
    average_message_chars: float = 0.0
    longest_message_chars: int = 0
    keywords: list[KeywordStat] = Field(default_factory=list)
    questions: list[dict] = Field(default_factory=list)
    question_count: int = 0
    action_items: list[dict] = Field(default_factory=list)
    action_item_count: int = 0
    tone: dict = Field(default_factory=dict)
    summary: str = ""
    first_message_at: str | None = None
    last_message_at: str | None = None
    length_by_role: dict = Field(default_factory=dict)


class ActivityDay(BaseModel):
    date: str
    weekday: str
    count: int = 0


class ConversationActivityResponse(BaseModel):
    days: int
    total_messages: int = 0
    active_days: int = 0
    busiest_day: ActivityDay | None = None
    daily: list[ActivityDay] = Field(default_factory=list)
    hourly: list[dict] = Field(default_factory=list)


class TitleCandidatesResponse(BaseModel):
    conversation_id: UUID
    current_title: str
    candidates: list[str] = Field(default_factory=list)
    based_on_messages: int = 0
