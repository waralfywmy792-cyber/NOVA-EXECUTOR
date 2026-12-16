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
