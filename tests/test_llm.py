import pytest
from nova_api.services.llm import (
    AIProviderError, AIProviderNotConfigured, _extract_reply, generate_reply,
)
from nova_api.config import settings

def test_extract_reply_from_openai_response():
    assert _extract_reply({"choices": [{"message": {"content": "Hello NOVA"}}]}) == "Hello NOVA"

def test_extract_reply_rejects_malformed_payload():
    with pytest.raises(AIProviderError):
        _extract_reply({"choices": []})

@pytest.mark.asyncio
async def test_provider_requires_server_side_key(monkeypatch):
    monkeypatch.setattr(settings, "ai_provider", "openai")
    monkeypatch.setattr(settings, "ai_api_key", None)
    with pytest.raises(AIProviderNotConfigured):
        await generate_reply([{"role": "user", "content": "Hello"}])

@pytest.mark.asyncio
async def test_provider_gateway_sends_server_key_and_returns_text(monkeypatch):
    captured = {}
    class FakeResponse:
        def raise_for_status(self): pass
        def json(self):
            return {"choices":[{"message":{"content":"NOVA is ready"}}]}
    class FakeClient:
        def __init__(self, *args, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): return False
        async def post(self, url, headers, json):
            captured.update(url=url, headers=headers, body=json)
            return FakeResponse()
    monkeypatch.setattr(settings, "ai_provider", "openai")
    monkeypatch.setattr(settings, "ai_api_key", "test-server-side-key")
    monkeypatch.setattr(settings, "ai_base_url", "https://provider.example/v1")
    monkeypatch.setattr("nova_api.services.llm.httpx.AsyncClient", FakeClient)
    reply = await generate_reply([{"role":"user","content":"Hello"}])
    assert reply == "NOVA is ready"
    assert captured["url"] == "https://provider.example/v1/chat/completions"
    assert captured["headers"]["Authorization"] == "Bearer test-server-side-key"
    assert captured["body"]["messages"][0]["role"] == "system"

# ---------------------------------------------------------------------------
# Provider response shapes + error taxonomy (all mocked, no network)
# ---------------------------------------------------------------------------
import httpx

from nova_api.services.llm import (
    AIProviderAuthError, AIProviderBadRequestError,
    AIProviderRateLimitError, AIProviderResponseError,
    AIProviderTimeoutError, AIProviderUnavailableError, _endpoint,
    build_context, classify_provider_status, derive_conversation_title,
    derive_title_from_messages, estimate_tokens, normalize_messages,
    parse_retry_after, provider_error_for_status, provider_status,
    redact_sensitive, summarize_messages_locally, truncate_message_content,
)


def test_extract_reply_content_parts_and_output_text():
    payload = {"choices": [{"message": {"content": [
        {"type": "text", "text": "مرحبا "},
        {"type": "output_text", "text": "بك"},
        {"type": "image", "image_url": "x"},
        "!",
    ]}}]}
    assert _extract_reply(payload) == "مرحبا بك!"
    assert _extract_reply({"output_text": "  direct  "}) == "direct"


@pytest.mark.parametrize("payload,category", [
    ({"choices": [{"message": {"content": "", "refusal": "no"}}]}, "refusal"),
    ({"choices": [{"message": {"content": ""},
                   "finish_reason": "content_filter"}]}, "content_filter"),
    ({"choices": [{"message": {"content": "  "}}]}, "empty_response"),
    ({"choices": [{"message": "nope"}]}, "malformed_response"),
    ("not-a-dict", "malformed_response"),
    ({"error": {"code": "server_error"}}, "malformed_response"),
])
def test_extract_reply_error_categories(payload, category):
    with pytest.raises(AIProviderResponseError) as caught:
        _extract_reply(payload)
    assert caught.value.category == category
    assert caught.value.retryable is False


def test_extract_reply_error_payload_rate_and_auth():
    with pytest.raises(AIProviderRateLimitError):
        _extract_reply({"error": {"code": "rate_limit_exceeded"}})
    with pytest.raises(AIProviderAuthError):
        _extract_reply({"error": {"code": "invalid_api_key"}})


@pytest.mark.parametrize("status_code,category,retryable", [
    (400, "bad_request", False), (401, "auth", False),
    (402, "quota", False), (403, "auth", False),
    (404, "model_not_found", False), (408, "timeout", True),
    (409, "conflict", True), (413, "request_too_large", False),
    (422, "bad_request", False), (429, "rate_limit", True),
    (500, "unavailable", True), (503, "unavailable", True),
    (418, "bad_request", False), (302, "provider_error", False),
])
def test_classify_provider_status(status_code, category, retryable):
    assert classify_provider_status(status_code) == (category, retryable)


def test_parse_retry_after_seconds_date_and_garbage():
    from datetime import datetime, timedelta, timezone
    from email.utils import format_datetime
    assert parse_retry_after("30") == 30.0
    assert parse_retry_after("99999") == 3600.0  # capped
    assert parse_retry_after(None) is None
    assert parse_retry_after("soon") is None
    now = datetime(2026, 12, 16, tzinfo=timezone.utc)
    header = format_datetime(now + timedelta(seconds=90))
    assert parse_retry_after(header, now=now) == pytest.approx(90, abs=1)
    past = format_datetime(now - timedelta(seconds=90))
    assert parse_retry_after(past, now=now) == 0.0


def test_provider_error_for_status_carries_hint_not_body():
    error = provider_error_for_status(429, {"Retry-After": "12"})
    assert isinstance(error, AIProviderRateLimitError)
    assert error.retryable and error.retry_after == 12.0
    assert error.status_code == 429 and "429" in str(error)
    auth = provider_error_for_status(401)
    assert isinstance(auth, AIProviderAuthError) and not auth.retryable


def test_endpoint_normalization_and_validation(monkeypatch):
    monkeypatch.setattr(settings, "ai_base_url",
                        "https://provider.example/v1/")
    assert _endpoint() == "https://provider.example/v1/chat/completions"
    monkeypatch.setattr(settings, "ai_base_url",
                        "https://provider.example/v1/chat/completions")
    assert _endpoint() == "https://provider.example/v1/chat/completions"
    for bad in ("ftp://provider.example/v1",
                "https://user:pass@provider.example/v1",
                "https://provider.example/v1?key=abc",
                "not a url"):
        monkeypatch.setattr(settings, "ai_base_url", bad)
        with pytest.raises(AIProviderNotConfigured):
            _endpoint()


def test_provider_status_never_exposes_key(monkeypatch):
    monkeypatch.setattr(settings, "ai_provider", "openai")
    monkeypatch.setattr(settings, "ai_api_key", "sk-super-secret-value")
    monkeypatch.setattr(settings, "ai_base_url",
                        "https://provider.example/v1")
    status = provider_status()
    assert status["configured"] is True
    assert status["endpoint_host"] == "provider.example"
    assert "super-secret" not in str(status)
    monkeypatch.setattr(settings, "ai_provider", "none")
    assert provider_status()["configured"] is False


def _install_fake_client(monkeypatch, behaviour):
    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, headers, json):
            return behaviour(url, headers, json)

    monkeypatch.setattr(settings, "ai_provider", "openai")
    monkeypatch.setattr(settings, "ai_api_key", "test-key")
    monkeypatch.setattr(settings, "ai_base_url",
                        "https://provider.example/v1")
    monkeypatch.setattr("nova_api.services.llm.httpx.AsyncClient", FakeClient)


def _http_error(status_code, headers=None):
    request = httpx.Request("POST", "https://provider.example/v1")
    response = httpx.Response(status_code, headers=headers or {},
                              request=request)
    return httpx.HTTPStatusError("boom", request=request, response=response)


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code,error_type,category", [
    (401, AIProviderAuthError, "auth"),
    (429, AIProviderRateLimitError, "rate_limit"),
    (500, AIProviderUnavailableError, "unavailable"),
    (404, AIProviderBadRequestError, "model_not_found"),
])
async def test_generate_reply_classifies_http_errors(
        monkeypatch, status_code, error_type, category):
    def behaviour(url, headers, json):
        raise _http_error(status_code, {"Retry-After": "7"})

    _install_fake_client(monkeypatch, behaviour)
    with pytest.raises(error_type) as caught:
        await generate_reply([{"role": "user", "content": "Hello"}])
    assert caught.value.category == category
    assert caught.value.status_code == status_code
    if status_code == 429:
        assert caught.value.retry_after == 7.0


@pytest.mark.asyncio
async def test_generate_reply_timeout_and_connect_errors(monkeypatch):
    request = httpx.Request("POST", "https://provider.example/v1")

    def timeout(url, headers, json):
        raise httpx.ReadTimeout("slow", request=request)

    _install_fake_client(monkeypatch, timeout)
    with pytest.raises(AIProviderTimeoutError) as caught:
        await generate_reply([{"role": "user", "content": "Hello"}])
    assert caught.value.retryable is True

    def connect(url, headers, json):
        raise httpx.ConnectError("down", request=request)

    _install_fake_client(monkeypatch, connect)
    with pytest.raises(AIProviderUnavailableError):
        await generate_reply([{"role": "user", "content": "Hello"}])


@pytest.mark.asyncio
async def test_generate_reply_invalid_json_and_options(monkeypatch):
    class BadJson:
        def raise_for_status(self):
            pass

        def json(self):
            raise ValueError("not json")

    _install_fake_client(monkeypatch, lambda *args: BadJson())
    with pytest.raises(AIProviderResponseError):
        await generate_reply([{"role": "user", "content": "Hello"}])

    captured = {}

    class Ok:
        def raise_for_status(self):
            pass

        def json(self):
            return {"choices": [{"message": {"content": "ok"}}]}

    def behaviour(url, headers, json):
        captured.update(body=json)
        return Ok()

    _install_fake_client(monkeypatch, behaviour)
    reply = await generate_reply(
        [{"role": "user", "content": "Hello"}],
        temperature=0.7, max_tokens=128, model="custom-model")
    assert reply == "ok"
    assert captured["body"]["model"] == "custom-model"
    assert captured["body"]["temperature"] == 0.7
    assert captured["body"]["max_tokens"] == 128


@pytest.mark.asyncio
async def test_generate_reply_validates_inputs(monkeypatch):
    _install_fake_client(monkeypatch, lambda *args: None)
    with pytest.raises(ValueError):
        await generate_reply([{"role": "user", "content": "x"}],
                             temperature=3)
    with pytest.raises(ValueError):
        await generate_reply([{"role": "user", "content": "x"}],
                             max_tokens=0)
    with pytest.raises(AIProviderBadRequestError):
        await generate_reply([{"role": "tool", "content": "x"}])
    monkeypatch.setattr(settings, "ai_provider", "anthropic")
    with pytest.raises(AIProviderNotConfigured):
        await generate_reply([{"role": "user", "content": "x"}])


# ---------------------------------------------------------------------------
# Redaction, token estimates, normalization, titles, summary, context
# ---------------------------------------------------------------------------

def test_redact_sensitive_values():
    text = ("mail me at sabir@example.com key sk-abcdefgh12345678 "
            "password=hunter2 Authorization: Bearer abcdefgh12345678 "
            "hash " + "a" * 48)
    cleaned = redact_sensitive(text)
    for secret in ("sabir@example.com", "sk-abcdefgh", "hunter2",
                   "abcdefgh12345678", "a" * 48):
        assert secret not in cleaned
    assert "[email]" in cleaned and "[redacted]" in cleaned
    assert redact_sensitive("كلام عادي من غير أسرار") == \
        "كلام عادي من غير أسرار"


def test_estimate_tokens_arabic_and_growth():
    assert estimate_tokens("") == 0
    assert estimate_tokens("hello") >= 1
    short = estimate_tokens("تعلم الإيطالية")
    long = estimate_tokens("تعلم الإيطالية والروسية كل يوم على الموبايل")
    assert 0 < short < long
    # Same character count: Arabic estimates more tokens than Latin.
    assert estimate_tokens("ا" * 40) > estimate_tokens("a" * 40)


def test_normalize_messages_merges_and_validates():
    merged = normalize_messages(
        [{"role": "USER", "content": " أول "},
         {"role": "user", "content": "تاني"},
         {"role": "assistant", "content": "رد"}],
        merge_consecutive=True)
    assert merged == [{"role": "user", "content": "أول\n\nتاني"},
                      {"role": "assistant", "content": "رد"}]
    for bad in ([], [{"role": "tool", "content": "x"}],
                [{"role": "user", "content": "   "}],
                [{"role": "user", "content": "a\x00b"}],
                ["not-a-dict"]):
        with pytest.raises(ValueError):
            normalize_messages(bad)
    with pytest.raises(ValueError):
        normalize_messages([{"role": "user", "content": "x"}] * 3,
                           max_messages=2)


def test_truncate_message_content_keeps_head_and_tail():
    text = "HEAD " + "x" * 500 + " TAIL"
    cut = truncate_message_content(text, 120)
    assert len(cut) <= 120
    assert cut.startswith("HEAD") and cut.endswith("TAIL")
    assert "[... truncated ...]" in cut
    assert truncate_message_content("short", 120) == "short"
    with pytest.raises(ValueError):
        truncate_message_content(text, 10)


def test_derive_conversation_title_arabic_and_english():
    assert derive_conversation_title(
        "من فضلك عايز أتعلم إيطالي وروسي مع بعض كل يوم") == \
        "عايز أتعلم إيطالي وروسي مع بعض كل يوم"
    assert derive_conversation_title(
        "Please plan my Italian study schedule for this week") == \
        "Plan my Italian study schedule for this week"
    assert derive_conversation_title(
        "# خطة التعلم\nشوف https://example.com/page دلوقتي") == "خطة التعلم"


def test_derive_conversation_title_long_secret_and_fallback():
    long_title = derive_conversation_title(
        "كلمة " * 40, max_length=30)
    assert len(long_title) <= 31 and long_title.endswith("…")
    secret_title = derive_conversation_title(
        "المفتاح بتاعي sk-abcdefgh12345678 خليه سر")
    assert "sk-abcdefgh" not in secret_title
    assert derive_conversation_title("") == "New conversation"
    assert derive_conversation_title("!!!") == "New conversation"
    assert derive_conversation_title("", fallback="عنوان") == "عنوان"
    with pytest.raises(ValueError):
        derive_conversation_title("x", max_length=5)


def test_derive_title_from_messages_prefers_first_user():
    messages = [{"role": "assistant", "content": "أهلا بيك في NOVA"},
                {"role": "user", "content": "عايز أبني مشروع كبير على مراحل"}]
    assert derive_title_from_messages(messages) == \
        "عايز أبني مشروع كبير على مراحل"
    assert derive_title_from_messages([]) == "New conversation"


def _history(count, prefix="رسالة"):
    return [{"role": "user" if i % 2 == 0 else "assistant",
             "content": f"{prefix} رقم {i} عن تعلم الإيطالية والروسية "
                        f"وهدفنا نتكلم بطلاقة قبل نهاية السنة"}
            for i in range(count)]


def test_summarize_messages_locally_picks_decisions_and_redacts():
    messages = _history(6) + [{
        "role": "user",
        "content": "اتفقنا إن الموعد النهائي يوم 30 ديسمبر والمفتاح "
                   "sk-abcdefgh12345678 ما يطلعش بره أبدا."}]
    summary = summarize_messages_locally(messages, max_chars=400)
    assert len(summary) <= 400
    assert "30" in summary and "اتفقنا" in summary
    assert "sk-abcdefgh" not in summary
    assert summary.startswith("- ")
    assert summarize_messages_locally([]) == ""
    assert summarize_messages_locally(
        [{"role": "user", "content": "قصيرة"}]) == "- user: قصيرة" or \
        "قصيرة" in summarize_messages_locally(
            [{"role": "user", "content": "قصيرة"}])
    with pytest.raises(ValueError):
        summarize_messages_locally(messages, max_chars=10)


def test_build_context_small_history_unchanged():
    messages = _history(3)
    context = build_context(messages, max_messages=19, max_tokens=6000)
    assert context["messages"] == messages
    assert context["summary"] is None
    assert context["included_messages"] == 3
    assert context["summarized_messages"] == 0
    assert context["dropped_messages"] == 0


def test_build_context_summarizes_older_turns():
    messages = _history(40)
    messages.append({"role": "user", "content": "إيه آخر حاجة اتفقنا عليها؟"})
    context = build_context(messages, max_messages=6, max_tokens=900)
    assert context["stored_messages"] == 41
    assert context["included_messages"] == 6
    assert context["summarized_messages"] == 35
    assert context["dropped_messages"] == 0
    assert context["messages"][0]["role"] == "system"
    assert "Summary of earlier" in context["messages"][0]["content"]
    assert context["messages"][-1]["content"] == \
        "إيه آخر حاجة اتفقنا عليها؟"
    assert context["estimated_tokens"] <= 900 + 40  # heuristic slack


def test_build_context_without_summary_drops_older():
    context = build_context(_history(30), max_messages=5,
                            max_tokens=6000, summarize=False)
    assert context["included_messages"] == 5
    assert context["dropped_messages"] == 25
    assert context["summary"] is None
    assert all(m["role"] != "system" for m in context["messages"])


def test_build_context_token_budget_truncates_huge_last_message():
    messages = [{"role": "user", "content": "بداية " + "كلمة " * 2000 +
                 " نهاية مهمة"}]
    context = build_context(messages, max_messages=19, max_tokens=256)
    assert context["truncated"] is True
    assert context["included_messages"] == 1
    assert "[... truncated ...]" in context["messages"][0]["content"]
    assert context["estimated_tokens"] <= 320


def test_build_context_single_message_window_and_validation():
    context = build_context(_history(10), max_messages=1, max_tokens=6000)
    assert context["included_messages"] == 1
    assert context["messages"][-1] == _history(10)[-1]
    with pytest.raises(ValueError):
        build_context(_history(2), max_messages=0)
    with pytest.raises(ValueError):
        build_context(_history(2), max_tokens=10)
    with pytest.raises(ValueError):
        build_context([])
