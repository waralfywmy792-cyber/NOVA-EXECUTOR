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
