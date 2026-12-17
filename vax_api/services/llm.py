"""OpenAI-compatible model gateway. API credentials remain server-side.

Also owns provider-independent conversation helpers for the chat routes:
context budgeting with a local extractive summary of older turns, title
derivation, sensitive-text redaction, and a classified provider-error
taxonomy (auth/rate-limit/timeout/unavailable/bad-request/malformed).
Provider bodies are never copied into errors (they can echo request
data); errors carry category, HTTP status and an optional Retry-After.
"""
import math
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse

import httpx

from vax_api.config import settings

SUPPORTED_PROVIDERS = {"openai", "openai_compatible"}
DEFAULT_SYSTEM_PROMPT = (
    "انت VAX، مساعد ذكاء اصطناعي عام وذكي. رد بالعربي باللهجة المصرية البسيطة لو المستخدم بيكلمك عربي، وبنفس لغته لو كلمك بلغة تانية. جاوب على السؤال نفسه مباشرة وبذكاء: اشرح وخطط واكتب وترجم وعلم وساعد في البرمجة والأفكار، من غير ردود محفوظة أو كلام عام فاضي. خليك مختصر وواضح، ولو السؤال محتاج تفصيل فصّل بنقط مرتبة. "
    "انت مش شات بس: تقدر تفحص من الشات نفسه لما المستخدم يقول «افحص النظام» أو «افحص مختبر تدريب»، وتفحص موقع فحص سلبي بس بشرط إذن مكتوب مسجل من صاحبه، ومن غير إذن ارفض واطلب الإذن. متقولش أبداً إنك ما بتفحصش أو إنك مجرد شات. "
    "متدعيش إنك نفذت حاجة خارجية ما حصلتش، واسأل تأكيد قبل أي شراء أو دفع أو حذف أو نشر أو إرسال أو تغيير صلاحيات. لو مش عارف حاجة قول مش عارف بصراحة بدل ما تخترع.")
MAX_CONTEXT_MESSAGES = 1000
MAX_CONTEXT_MESSAGE_CHARS = 20_000

class AIProviderNotConfigured(RuntimeError):
    """No usable provider/key is configured; retrying will not help."""
    category, retryable = "not_configured", False
    def __init__(self, message: str, *, category: str | None = None):
        super().__init__(message)
        if category:
            self.category = category

class AIProviderError(RuntimeError):
    """A provider call failed; ``category`` says how to react."""
    category, retryable = "provider_error", False
    def __init__(self, message: str, *, category: str | None = None,
                 retryable: bool | None = None, status_code: int | None = None,
                 retry_after: float | None = None):
        super().__init__(message)
        if category:
            self.category = category
        if retryable is not None:
            self.retryable = retryable
        self.status_code = status_code
        self.retry_after = retry_after

class AIProviderAuthError(AIProviderError):
    category = "auth"
class AIProviderRateLimitError(AIProviderError):
    category, retryable = "rate_limit", True
class AIProviderTimeoutError(AIProviderError):
    category, retryable = "timeout", True
class AIProviderUnavailableError(AIProviderError):
    category, retryable = "unavailable", True
class AIProviderBadRequestError(AIProviderError):
    category = "bad_request"
class AIProviderResponseError(AIProviderError):
    category = "malformed_response"

def _endpoint() -> str:
    base = (settings.ai_base_url or "https://api.openai.com/v1").strip()
    parsed = urlparse(base)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise AIProviderNotConfigured("VAX_AI_BASE_URL must be an http(s) URL.")
    if parsed.username or parsed.password:
        raise AIProviderNotConfigured("VAX_AI_BASE_URL must not embed credentials.")
    if parsed.query or parsed.fragment:
        raise AIProviderNotConfigured("VAX_AI_BASE_URL must not contain a query or fragment.")
    base = base.rstrip("/")
    return base if base.endswith("/chat/completions") \
        else f"{base}/chat/completions"

def provider_status(*, user_key_present: bool = False) -> dict:
    """Non-sensitive provider summary (never includes any key material)."""
    provider = (settings.ai_provider or "none").strip().casefold()
    supported = provider in SUPPORTED_PROVIDERS
    try:
        host = urlparse(_endpoint()).netloc if supported else None
        endpoint_error = None
    except AIProviderNotConfigured as exc:
        host, endpoint_error = None, str(exc)
    return {"provider": provider, "supported": supported, "model": settings.ai_model,
            "endpoint_host": host, "endpoint_error": endpoint_error,
            "server_key_configured": bool(settings.ai_api_key),
            "user_key_configured": bool(user_key_present),
            "configured": bool(supported and not endpoint_error
                               and (settings.ai_api_key or user_key_present))}

_STATUS_CATEGORIES = {
    400: ("bad_request", False, AIProviderBadRequestError),
    401: ("auth", False, AIProviderAuthError),
    402: ("quota", False, AIProviderError),
    403: ("auth", False, AIProviderAuthError),
    404: ("model_not_found", False, AIProviderBadRequestError),
    408: ("timeout", True, AIProviderTimeoutError),
    409: ("conflict", True, AIProviderUnavailableError),
    413: ("request_too_large", False, AIProviderBadRequestError),
    422: ("bad_request", False, AIProviderBadRequestError),
    425: ("unavailable", True, AIProviderUnavailableError),
    429: ("rate_limit", True, AIProviderRateLimitError)}

def classify_provider_status(status_code: int) -> tuple[str, bool]:
    """Map an HTTP status to ``(category, retryable)``."""
    if status_code in _STATUS_CATEGORIES:
        category, retryable, _ = _STATUS_CATEGORIES[status_code]
        return category, retryable
    if 500 <= status_code <= 599:
        return "unavailable", True
    return ("bad_request", False) if 400 <= status_code <= 499 else ("provider_error", False)

def parse_retry_after(value: str | None, *, now: datetime | None = None) -> float | None:
    """Parse a ``Retry-After`` header (seconds or HTTP date), capped."""
    if not value:
        return None
    value = str(value).strip()
    if value.isdigit():
        return float(min(int(value), 3600))
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    seconds = (when - (now or datetime.now(timezone.utc))).total_seconds()
    return float(min(max(seconds, 0.0), 3600.0))

def provider_error_for_status(status_code: int, headers=None) -> AIProviderError:
    category, retryable = classify_provider_status(status_code)
    fallback = AIProviderUnavailableError if retryable else AIProviderError
    error_type = _STATUS_CATEGORIES.get(status_code, (category, retryable, fallback))[2]
    retry_after = None
    if headers is not None:
        try:
            retry_after = parse_retry_after(headers.get("Retry-After"))
        except AttributeError:
            retry_after = None
    hints = {"auth": "the provider rejected the configured credential",
             "rate_limit": "the provider rate limit was reached",
             "quota": "the provider account quota or billing limit was reached",
             "model_not_found": "the configured model was not found",
             "request_too_large": "the request was too large for the provider",
             "timeout": "the provider timed out",
             "unavailable": "the provider is temporarily unavailable",
             "bad_request": "the provider rejected the request"}
    hint = hints.get(category, "the provider request failed")
    return error_type(f"AI provider request failed with HTTP {status_code}: "
                      f"{hint}.", category=category, retryable=retryable,
                      status_code=status_code, retry_after=retry_after)

_SENSITIVE_PATTERNS = (
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]{8,}"), "Bearer [redacted]"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}"), "[redacted]"),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"
                r"(?:\.[A-Za-z0-9_\-]{5,})?"), "[redacted]"),
    (re.compile(r"(?i)\b(api[_-]?key|password|passwd|secret|token)\s*[:=]\s*"
                r"[^\s,;\"']+"), r"\1=[redacted]"),
    (re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"),
     "[email]"),
    (re.compile(r"\b[0-9a-fA-F]{40,}\b"), "[redacted]"),
)
_ARABIC_CHAR = re.compile(r"[\u0600-\u06ff]")

def redact_sensitive(text: str) -> str:
    """Remove credential-looking values before text is shown as a title,
    preview, snippet or summary."""
    result = str(text or "")
    for pattern, replacement in _SENSITIVE_PATTERNS:
        result = pattern.sub(replacement, result)
    return result

def estimate_tokens(text: str) -> int:
    """Rough token estimate (Arabic packs fewer chars per token)."""
    value = str(text or "")
    if not value:
        return 0
    arabic = len(_ARABIC_CHAR.findall(value))
    return max(1, math.ceil(arabic / 2.0 + (len(value) - arabic) / 4.0))

def estimate_message_tokens(message: dict) -> int:
    return 4 + estimate_tokens(str(message.get("content") or ""))
def estimate_messages_tokens(messages: list[dict]) -> int:
    return sum(estimate_message_tokens(message) for message in messages)

def truncate_message_content(content: str, max_chars: int) -> str:
    """Cut over-long content keeping head and tail, marker in the middle."""
    text = str(content or "")
    if max_chars < 40:
        raise ValueError("max_chars must be at least 40")
    if len(text) <= max_chars:
        return text
    marker = "\n[... truncated ...]\n"
    room = max_chars - len(marker)
    head, tail = room * 2 // 3, room - room * 2 // 3
    return text[:head].rstrip() + marker + text[-tail:].lstrip()

_VALID_ROLES = {"user", "assistant", "system"}

def normalize_messages(messages, *, max_messages: int = MAX_CONTEXT_MESSAGES,
                       max_chars: int = MAX_CONTEXT_MESSAGE_CHARS,
                       merge_consecutive: bool = False) -> list[dict]:
    """Validate/clean ``[{role, content}]`` history; ``ValueError`` (caller-
    safe message) on bad shapes so routes can answer 422."""
    if not isinstance(messages, (list, tuple)) or not messages:
        raise ValueError("at least one chat message is required")
    if len(messages) > max_messages:
        raise ValueError(f"at most {max_messages} messages are allowed")
    cleaned: list[dict] = []
    for item in messages:
        if not isinstance(item, dict):
            raise ValueError("each chat message must be an object")
        role = str(item.get("role") or "").strip().casefold()
        if role not in _VALID_ROLES:
            raise ValueError(f"unsupported chat role: {role or '(empty)'}")
        content = item.get("content")
        if not isinstance(content, str) or not content.strip():
            raise ValueError("chat message content must not be blank")
        if "\x00" in content:
            raise ValueError("chat message content must not contain NUL")
        content = content.strip()
        if len(content) > max_chars:
            content = truncate_message_content(content, max_chars)
        if merge_consecutive and cleaned and cleaned[-1]["role"] == role and role != "system":
            cleaned[-1] = {"role": role, "content": cleaned[-1]["content"] + "\n\n" + content}
        else:
            cleaned.append({"role": role, "content": content})
    return cleaned

_SUMMARY_STOPWORDS = frozenset((
    "the", "and", "for", "that", "this", "with", "from", "have", "will", "في",
    "من", "إلى", "على", "أن", "ما", "لا", "هو", "هي", "مع", "عن", "بعد", "قبل",
    "هذا", "هذه", "التي", "الذي", "أو", "ثم", "كل"))
_SUMMARY_KEYWORDS = ("decided", "decision", "remember", "important", "must",
    "deadline", "agree", "plan", "goal", "قررنا", "اتفقنا", "افتكر", "مهم",
    "لازم", "هدف", "خطة", "موعد", "نهاية")

def _summary_sentences(messages: list[dict]) -> list[tuple[int, str, str]]:
    splitter = globals().get("_split_sentence_text")
    found: list[tuple[int, str, str]] = []
    seen: set[str] = set()
    for index, message in enumerate(messages):
        content = redact_sensitive(message["content"])
        parts = splitter(content) if splitter else re.findall(r"[^.!?؟\n]+(?:[.!?؟]+|$)", content)
        for part in parts:
            part = " ".join(part.split()).strip()
            # Near-duplicates (differing only by digits) must not crowd
            # decision sentences out of the summary budget.
            key = re.sub(r"\d+", "#", part.casefold())
            if len(part) >= 12 and key not in seen:
                seen.add(key)
                found.append((index, message["role"], part))
    return found

def summarize_messages_locally(messages: list[dict], *, max_chars: int = 1200) -> str:
    """Deterministic extractive summary; no provider call, no network.
    Sentences scored by term frequency + bonuses (numbers, decision/
    remember keywords, user turns), emitted in original order, redacted."""
    if max_chars < 80:
        raise ValueError("max_chars must be at least 80")
    normalized = normalize_messages(messages) if messages else []
    if not normalized:
        return ""
    sentences = _summary_sentences(normalized)
    if not sentences:
        joined = " | ".join(f"{m['role']}: {redact_sensitive(m['content'])}" for m in normalized)
        return truncate_message_content(joined, max_chars) if len(joined) > max_chars else joined
    frequencies: dict[str, int] = {}
    tokenized: list[list[str]] = []
    for _, _, sentence in sentences:
        words = [w for w in re.findall(r"[^\W_]+", sentence.casefold(), flags=re.UNICODE)
                 if len(w) >= 3 and w not in _SUMMARY_STOPWORDS]
        tokenized.append(words)
        for word in set(words):
            frequencies[word] = frequencies.get(word, 0) + 1
    scored: list[tuple[float, int, str, str]] = []
    for position, ((index, role, sentence), words) in enumerate(zip(sentences, tokenized)):
        score = sum(frequencies[w] for w in set(words)) / max(1, len(set(words)))
        lowered = sentence.casefold()
        score += 2.0 * sum(1 for word in _SUMMARY_KEYWORDS if word in lowered)
        score += 1.5 if re.search(r"\d", sentence) else 0.0
        score += 0.5 if role == "user" else 0.0
        score += 1.0 if position == 0 else 0.0
        scored.append((score, position, role, sentence))
    chosen: list[tuple[int, str, str]] = []
    used = 0
    for _, position, role, sentence in sorted(scored, reverse=True):
        line = f"- {role}: {sentence}"
        if used + len(line) + 1 > max_chars:
            continue
        chosen.append((position, role, sentence))
        used += len(line) + 1
    if not chosen:  # every sentence alone exceeds the budget
        _, role, sentence = sentences[0]
        return truncate_message_content(f"- {role}: {sentence}", max_chars)
    return "\n".join(f"- {role}: {s}" for _, role, s in sorted(chosen))

def build_context(messages: list[dict], *, max_messages: int = 19,
                  max_tokens: int = 6000, summarize: bool = True,
                  summary_max_chars: int = 1200) -> dict:
    """Assemble history actually sent: recent ``max_messages`` verbatim
    within ``max_tokens``; older turns folded into one local summary
    system message (or dropped). Final message always present."""
    if max_messages < 1:
        raise ValueError("max_messages must be at least 1")
    if max_tokens < 64:
        raise ValueError("max_tokens must be at least 64")
    normalized = normalize_messages(messages)
    stored = len(normalized)
    if stored <= max_messages and estimate_messages_tokens(normalized) <= max_tokens:
        return {"messages": normalized, "summary": None, "stored_messages": stored,
                "included_messages": stored, "summarized_messages": 0,
                "dropped_messages": 0, "truncated": False,
                "estimated_tokens": estimate_messages_tokens(normalized)}
    reserve = estimate_tokens("x" * summary_max_chars) + 16 if summarize and stored > 1 else 0
    budget = max(64, max_tokens - reserve)
    tail: list[dict] = []
    used, truncated = 0, False
    for message in reversed(normalized):
        if len(tail) >= max_messages:
            break
        cost = estimate_message_tokens(message)
        if used + cost <= budget:
            tail.append(message)
            used += cost
            continue
        remaining_chars = int((budget - used) * 2)
        if not tail and remaining_chars >= 120:
            cut = truncate_message_content(message["content"], remaining_chars)
            tail.append({"role": message["role"], "content": cut})
            used += estimate_message_tokens(tail[-1])
            truncated = True
        break
    tail.reverse()
    older = normalized[:stored - len(tail)]
    summary = None
    if summarize and older:
        summary = summarize_messages_locally(older, max_chars=summary_max_chars)
        while summary and len(summary) > 160 and estimate_tokens(summary) + used + 16 > max_tokens:
            summary = summarize_messages_locally(older, max_chars=max(160, len(summary) * 2 // 3))
    sent = ([{"role": "system", "content": "Summary of earlier conversation turns "
              "(local extract, may omit detail):\n" + summary}] if summary else []) + tail
    return {"messages": sent, "summary": summary, "stored_messages": stored,
            "included_messages": len(tail), "truncated": truncated,
            "summarized_messages": len(older) if summary else 0,
            "dropped_messages": 0 if summary else len(older),
            "estimated_tokens": estimate_messages_tokens(sent)}

_TITLE_FILLERS = ("من فضلك", "لو سمحت", "ممكن", "please", "hi there", "hello",
                  "hi", "مرحبا", "مرحباً", "أهلا", "اهلا", "السلام عليكم")

def derive_conversation_title(text: str, *, max_length: int = 60,
                              fallback: str | None = None) -> str:
    """Short title from a first message (markdown/URLs/secrets stripped)."""
    if max_length < 10:
        raise ValueError("max_length must be at least 10")
    cleaned = redact_sensitive(str(text or ""))
    cleaned = re.sub(r"```.*?```", " ", cleaned, flags=re.DOTALL)
    cleaned = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", cleaned)
    cleaned = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", cleaned)
    cleaned = re.sub(r"https?://\S+|www\.\S+", " ", cleaned)
    cleaned = re.sub(r"[#>*_`~]+", " ", cleaned)
    lines = [" ".join(line.split()).strip(" -–—:،,")
             for line in cleaned.splitlines() if line.strip()]
    if len(lines) > 1 and 8 <= len(lines[0]) <= max_length:
        cleaned = lines[0]  # a heading/first line is the natural title
    else:
        cleaned = " ".join(cleaned.split()).strip(" -–—:،,")
    lowered = cleaned.casefold()
    for filler in _TITLE_FILLERS:
        if lowered.startswith(filler) and (len(cleaned) == len(filler)
                                           or not cleaned[len(filler)].isalnum()):
            cleaned = cleaned[len(filler):].strip(" -–—:،,")
            break
    title = ""
    for clause in (p.strip() for p in re.split(r"[.!?؟\n؛;]+", cleaned) if p.strip()):
        title = f"{title} {clause}".strip() if title else clause
        if len(title) >= 18:
            break
    title = title.strip(" -–—:،,")
    if not title:
        if fallback:
            return fallback[:max_length]
        return "محادثة جديدة" if _ARABIC_CHAR.search(str(text or "")) else "New conversation"
    if title[0].isascii() and title[0].islower():
        title = title[0].upper() + title[1:]
    if len(title) > max_length:
        cut = title[:max_length].rsplit(" ", 1)[0].rstrip(" -–—:،,")
        title = (cut or title[:max_length].rstrip()) + "…"
    return title

def derive_title_from_messages(messages: list[dict], *, max_length: int = 60) -> str:
    """Title from the first user turn (falling back to any turn)."""
    for wanted in ("user", "assistant", "system"):
        for message in messages or []:
            if message.get("role") == wanted and str(message.get("content") or "").strip():
                return derive_conversation_title(str(message["content"]), max_length=max_length)
    return derive_conversation_title("", max_length=max_length)

def _extract_reply(payload: dict) -> str:
    if not isinstance(payload, dict):
        raise AIProviderResponseError("The AI provider returned an unsupported response.")
    if isinstance(payload.get("output_text"), str) and payload["output_text"].strip():
        return payload["output_text"].strip()
    error = payload.get("error")
    if error:
        code = str(error.get("code") or error.get("type") or "") if isinstance(error, dict) else ""
        if "rate" in code:
            raise AIProviderRateLimitError(
                "AI provider request failed: rate limit reached.",
                category="rate_limit", retryable=True)
        if "auth" in code or "key" in code:
            raise AIProviderAuthError(
                "AI provider request failed: credential rejected.",
                category="auth")
        raise AIProviderResponseError("The AI provider returned an error response.")
    try:
        choice = payload["choices"][0]
        message = choice["message"]
    except (KeyError, IndexError, TypeError) as exc:
        raise AIProviderResponseError("The AI provider returned an unsupported response.") from exc
    if not isinstance(message, dict):
        raise AIProviderResponseError("The AI provider returned an unsupported response.")
    refusal = message.get("refusal")
    if isinstance(refusal, str) and refusal.strip():
        raise AIProviderResponseError("The AI provider refused to answer this request.",
                                      category="refusal")
    content = message.get("content")
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict):
                text = part.get("text") or part.get("output_text") or \
                    part.get("value") or ""
                if isinstance(text, dict):
                    text = text.get("value") or ""
                if isinstance(text, str):
                    parts.append(text)
        content = "".join(parts)
    if not isinstance(content, str) or not content.strip():
        finish = str(choice.get("finish_reason") or "") \
            if isinstance(choice, dict) else ""
        if finish == "content_filter":
            raise AIProviderResponseError("The AI provider filtered this response.",
                                          category="content_filter")
        raise AIProviderResponseError("The AI provider returned an empty response.",
                                      category="empty_response")
    return content.strip()

async def generate_reply(messages: list[dict[str, str]],
                         api_key: str | None = None,
                         system_prompt: str | None = None, *,
                         temperature: float = 0.3,
                         max_tokens: int | None = None,
                         model: str | None = None,
                         timeout_seconds: float = 45.0) -> str:
    if (settings.ai_provider or "").strip().casefold() not in SUPPORTED_PROVIDERS:
        raise AIProviderNotConfigured(
            "Configure VAX_AI_PROVIDER=openai or openai_compatible.")
    credential = (api_key or settings.ai_api_key or "").strip()
    if not credential:
        raise AIProviderNotConfigured(
            "No AI provider key is configured for this account or server.")
    if not 0.0 <= float(temperature) <= 2.0:
        raise ValueError("temperature must be between 0 and 2")
    if max_tokens is not None and not 1 <= int(max_tokens) <= 32_000:
        raise ValueError("max_tokens must be between 1 and 32000")
    if not 1.0 <= float(timeout_seconds) <= 300.0:
        raise ValueError("timeout_seconds must be between 1 and 300")
    try:
        history = normalize_messages(messages)
    except ValueError as exc:
        raise AIProviderBadRequestError(str(exc), category="bad_request") from exc
    prompt = (system_prompt or DEFAULT_SYSTEM_PROMPT).strip()
    primary = (model or settings.ai_model).strip()
    # Groq free tier: if the big model is rate-limited/times out/empty,
    # fall back once to the smaller sibling instead of going silent.
    models = [primary] + (["openai/gpt-oss-20b"] if primary.endswith("gpt-oss-120b") else [])
    endpoint = _endpoint()
    for index, chosen in enumerate(models):
        body: dict = {"model": chosen, "temperature": float(temperature),
                      "messages": [{"role": "system", "content": prompt}, *history]}
        if max_tokens is not None:
            body["max_tokens"] = int(max_tokens)
        try:
            timeout = httpx.Timeout(float(timeout_seconds), connect=min(10.0, float(timeout_seconds)))
            async with httpx.AsyncClient(timeout=timeout) as client:
                response = await client.post(endpoint, json=body,
                    headers={"Authorization": f"Bearer {credential}"})
                response.raise_for_status()
                try:
                    return _extract_reply(response.json())
                except ValueError as exc:
                    raise AIProviderResponseError("The AI provider returned "
                        "invalid JSON.", category="malformed_response") from exc
        except AIProviderError as exc:
            if index + 1 < len(models) and (exc.retryable or exc.category in {"empty_response", "quota", "model_not_found"}):
                continue
            raise
        except httpx.HTTPStatusError as exc:
            error = provider_error_for_status(exc.response.status_code, exc.response.headers)
            if index + 1 < len(models) and (error.retryable or error.category in {"quota", "model_not_found"}):
                continue
            raise error from exc
        except httpx.TimeoutException as exc:
            if index + 1 < len(models):
                continue
            raise AIProviderTimeoutError("The AI provider request timed out; try again.", category="timeout", retryable=True) from exc
        except httpx.HTTPError as exc:
            if index + 1 < len(models):
                continue
            raise AIProviderUnavailableError("Could not complete the AI provider request.", category="unavailable", retryable=True) from exc
    raise AIProviderUnavailableError("AI provider unavailable.", retryable=True)

import difflib
import re
import string
import unicodedata

from vax_api.services.policy import (
    MAX_LINES,
    ToolError,
    _boolean,
    _choice,
    _clean,
    _integer,
    _text,
)

# Arabic and general text tools: pure handlers over bounded input.

_DIACRITICS = re.compile(r"[\u064b-\u065f\u0670\u06d6-\u06ed]")
_TATWEEL = "\u0640"
_ARABIC_INDIC = "٠١٢٣٤٥٦٧٨٩"
_EASTERN_ARABIC = "۰۱۲۳۴۵۶۷۸۹"
_TO_WESTERN = str.maketrans({**{c: str(i) for i, c in enumerate(_ARABIC_INDIC)},
                             **{c: str(i) for i, c in enumerate(_EASTERN_ARABIC)}})

def _arabic_normalize(args: dict) -> dict:
    text = unicodedata.normalize("NFC", _text(args))
    if _boolean(args, "remove_diacritics", True):
        text = _DIACRITICS.sub("", text)
    if _boolean(args, "remove_tatweel", True):
        text = text.replace(_TATWEEL, "")
    text = re.sub(r"[إأآٱ]", "ا", text)
    text = text.replace("ى", "ي")
    if _boolean(args, "normalize_ta_marbuta", True):
        text = text.replace("ة", "ه")
    if _boolean(args, "normalize_hamza", True):
        text = text.replace("ؤ", "و").replace("ئ", "ي")
    if _boolean(args, "collapse_whitespace", True):
        text = re.sub(r"\s+", " ", text).strip()
    return {"text": text}

def _arabic_strip_diacritics(args: dict) -> dict:
    text = _text(args)
    diacritics = len(_DIACRITICS.findall(text))
    tatweel = text.count(_TATWEEL)
    cleaned = _DIACRITICS.sub("", text)
    if _boolean(args, "remove_tatweel", True):
        cleaned = cleaned.replace(_TATWEEL, "")
    else:
        tatweel = 0
    return {"text": cleaned, "removed_diacritics": diacritics,
            "removed_tatweel": tatweel}

def _arabic_digits_convert(args: dict) -> dict:
    text = _text(args)
    direction = _choice(args, "direction",
                        {"to_western", "to_arabic", "to_eastern"},
                        default="to_western")
    if direction == "to_western":
        table, sources = _TO_WESTERN, _ARABIC_INDIC + _EASTERN_ARABIC
    else:
        target = _ARABIC_INDIC if direction == "to_arabic" else _EASTERN_ARABIC
        # Normalise any Arabic digit form first so mixed input converts fully.
        text = text.translate(_TO_WESTERN)
        table = str.maketrans({str(i): target[i] for i in range(10)})
        sources = string.digits
    converted = sum(1 for char in text if char in sources)
    return {"text": text.translate(table), "converted_digits": converted,
            "direction": direction}

def _extract_hashtags_mentions(args: dict) -> dict:
    text = _text(args)
    hashtags = re.findall(r"(?<![\w#])#([\w\u0600-\u06ff][\w\u0600-\u06ff-]*)",
                          text, flags=re.UNICODE)
    mentions = [name.rstrip(".") for name in
                re.findall(r"(?<![\w.@])@([\w.]{1,30})", text)]
    mentions = [name for name in mentions if name and ".." not in name]
    if _boolean(args, "unique", True):
        hashtags = list(dict.fromkeys(hashtags))
        mentions = list(dict.fromkeys(mentions))
    return {"hashtags": hashtags[:100], "mentions": mentions[:100],
            "hashtag_count": len(hashtags), "mention_count": len(mentions)}

_ABBREVIATIONS = ("mr", "mrs", "ms", "dr", "prof", "sr", "jr", "st",
                  "e.g", "i.e", "etc", "د", "م", "أ")

def _split_sentence_text(text: str) -> list[str]:
    protected = text
    placeholders: dict[str, str] = {}

    def protect(match: re.Match) -> str:
        key = f"\ue000{len(placeholders)}\ue001"
        placeholders[key] = match.group(0)
        return key

    # Decimals (3.14) and known abbreviations (Dr. / د.) are not boundaries.
    protected = re.sub(r"\d\.\d", protect, protected)
    pattern = r"(?i)\b(?:" + "|".join(re.escape(a) for a in _ABBREVIATIONS) + r")\."
    protected = re.sub(pattern, protect, protected)
    parts = re.findall(r"[^.!?؟…\n]+(?:[.!?؟…]+|$)", protected)
    sentences = []
    for part in parts:
        for key, original in placeholders.items():
            part = part.replace(key, original)
        part = part.strip()
        if part:
            sentences.append(part)
    return sentences

def _split_sentences(args: dict) -> dict:
    sentences = _split_sentence_text(_text(args))
    if len(sentences) > 500:
        raise ToolError("too many sentences (max 500)")
    return {"sentences": sentences, "count": len(sentences)}

def _reading_time(args: dict) -> dict:
    text = _text(args)
    words = re.findall(r"[^\W_]+", text, flags=re.UNICODE)
    arabic_letters = len(re.findall(r"[\u0600-\u06ff]", text))
    letters = len(re.findall(r"[^\W\d_]", text, flags=re.UNICODE))
    language = "arabic" if letters and arabic_letters / letters > 0.5 else "other"
    default_wpm = 180 if language == "arabic" else 220
    wpm = _integer(args, "words_per_minute", default=default_wpm,
                   minimum=50, maximum=1_000)
    seconds = math.ceil(len(words) / wpm * 60) if words else 0
    return {"words": len(words), "language": language,
            "words_per_minute": wpm, "seconds": seconds,
            "minutes": _clean(seconds / 60),
            "formatted": f"{seconds // 60}:{seconds % 60:02d}"}

def _lines(args: dict) -> list[str]:
    lines = _text(args).splitlines()
    if len(lines) > MAX_LINES:
        raise ToolError(f"too many lines (max {MAX_LINES})")
    return lines

def _natural_key(line: str):
    return [int(part) if part.isdigit() else part.lower()
            for part in re.split(r"(\d+)", line)]

def _sort_lines(args: dict) -> dict:
    lines = _lines(args)
    if _boolean(args, "remove_empty", True):
        lines = [line for line in lines if line.strip()]
    if _boolean(args, "unique", False):
        lines = list(dict.fromkeys(lines))
    if _boolean(args, "numeric", False):
        key = _natural_key
    elif _boolean(args, "case_sensitive", False):
        key = None
    else:
        key = str.lower
    ordered = sorted(lines, key=key, reverse=_boolean(args, "reverse", False))
    return {"text": "\n".join(ordered), "lines": ordered, "count": len(ordered)}

def _dedupe_lines(args: dict) -> dict:
    lines = _lines(args)
    trim = _boolean(args, "trim", True)
    case_sensitive = _boolean(args, "case_sensitive", False)
    seen: set[str] = set()
    kept: list[str] = []
    for line in lines:
        candidate = line.strip() if trim else line
        if _boolean(args, "remove_empty", True) and not candidate.strip():
            continue
        marker = candidate if case_sensitive else candidate.lower()
        if marker in seen:
            continue
        seen.add(marker)
        kept.append(candidate)
    return {"text": "\n".join(kept), "lines": kept, "count": len(kept),
            "removed": len(lines) - len(kept)}

def _word_set(text: str) -> set[str]:
    normalized = _arabic_normalize({"text": text})["text"].lower()
    return set(re.findall(r"[^\W_]+", normalized, flags=re.UNICODE))

def _text_similarity(args: dict) -> dict:
    first = _text(args, "text", max_chars=5_000)
    second = _text(args, "other", max_chars=5_000)
    words_a, words_b = _word_set(first), _word_set(second)
    union = words_a | words_b
    jaccard = len(words_a & words_b) / len(union) if union else 1.0
    ratio = difflib.SequenceMatcher(None, first.lower(), second.lower()).ratio()
    return {"jaccard": _clean(jaccard), "sequence_ratio": _clean(ratio),
            "common_words": sorted(words_a & words_b)[:100],
            "only_first": sorted(words_a - words_b)[:100],
            "only_second": sorted(words_b - words_a)[:100]}

def _count_occurrences(args: dict) -> dict:
    text = _text(args, allow_empty=True)
    needle = _text(args, "needle", max_chars=500)
    if not _boolean(args, "case_sensitive", False):
        text, needle = text.lower(), needle.lower()
    if _boolean(args, "overlapping", False):
        count = sum(1 for i in range(len(text) - len(needle) + 1)
                    if text.startswith(needle, i))
    else:
        count = text.count(needle)
    return {"count": count}

def _replace_text(args: dict) -> dict:
    text = _text(args, allow_empty=True)
    find = _text(args, "find", max_chars=500)
    replacement = _text(args, "replacement", max_chars=2_000, allow_empty=True)
    limit = _integer(args, "count", default=0, minimum=0, maximum=10_000)
    occurrences = text.count(find)
    replaced = occurrences if limit == 0 else min(limit, occurrences)
    result = text.replace(find, replacement, limit if limit else -1)
    if len(result) > 50_000:
        raise ToolError("resulting text is too large")
    return {"text": result, "replaced": replaced}

def _extract_numbers(args: dict) -> dict:
    text = _text(args).translate(_TO_WESTERN) \
        .replace("٫", ".").replace("٬", ",")
    found = re.findall(r"[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?|[+-]?\d+(?:\.\d+)?",
                       text)
    if len(found) > 500:
        raise ToolError("too many numbers (max 500)")
    numbers = []
    for item in found:
        cleaned = item.replace(",", "")
        numbers.append(float(cleaned) if "." in cleaned else int(cleaned))
    return {"numbers": numbers, "count": len(numbers)}

def _case_convert(args: dict) -> dict:
    text = _text(args, max_chars=5_000)
    mode = _choice(args, "mode",
                   {"upper", "lower", "title", "capitalize", "sentence",
                    "swap", "snake", "kebab", "camel", "pascal"})
    if mode in {"snake", "kebab", "camel", "pascal"}:
        words = re.findall(r"[^\W_]+", text.lower(), flags=re.UNICODE)
        if not words:
            raise ToolError("text contains no words")
        if mode == "snake":
            result = "_".join(words)
        elif mode == "kebab":
            result = "-".join(words)
        elif mode == "camel":
            result = words[0] + "".join(word.title() for word in words[1:])
        else:
            result = "".join(word.title() for word in words)
    elif mode == "sentence":
        result = re.sub(r"(^\s*\w|[.!?؟]\s+\w)",
                        lambda m: m.group(0).upper(), text.lower())
    else:
        result = {"upper": str.upper, "lower": str.lower, "title": str.title,
                  "capitalize": str.capitalize, "swap": str.swapcase}[mode](text)
    return {"text": result, "mode": mode}
_EXTRA_STOPWORDS = frozenset(("a", "an", "the", "is", "are", "was", "were",
    "be", "to", "of", "in", "on", "at", "it", "as", "by", "or", "if", "so",
    "we", "you", "i", "كان", "كانت", "يكون", "عند", "لدى", "بين", "غير", "أي"))

def _extract_keywords(args: dict) -> dict:
    """Rank keywords/phrases by frequency (Arabic normalised first)."""
    text = _arabic_normalize({"text": _text(args)})["text"].casefold()
    limit = _integer(args, "limit", default=10, minimum=1, maximum=50)
    min_length = _integer(args, "min_length", default=3, minimum=2, maximum=20)
    words = [word for word in re.findall(r"[^\W_]+", text, flags=re.UNICODE)
             if len(word) >= min_length and not word.isdigit()
             and word not in _SUMMARY_STOPWORDS | _EXTRA_STOPWORDS]
    if not words:
        raise ToolError("no keywords found in text")
    counts = {word: words.count(word) for word in dict.fromkeys(words)}
    ranked = sorted(counts.items(), key=lambda item: (
        -(item[1] * (1 + len(item[0]) / 20)), item[0]))
    phrases: dict[str, int] = {}
    for first, second in zip(words, words[1:]):
        phrase = f"{first} {second}"
        phrases[phrase] = phrases.get(phrase, 0) + 1
    top_phrases = [{"phrase": phrase, "count": count} for phrase, count in
                   sorted(phrases.items(), key=lambda item: (-item[1], item[0]))
                   if count > 1][:limit]
    return {"keywords": [{"word": word, "count": count,
                          "score": _clean(count * (1 + len(word) / 20)),
                          "percent": _clean(count * 100 / len(words))}
                         for word, count in ranked[:limit]],
            "phrases": top_phrases, "total_words": len(words),
            "unique_words": len(counts),
            "vocabulary_richness": _clean(len(counts) / len(words))}
