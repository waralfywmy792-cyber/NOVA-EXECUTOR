"""OpenAI-compatible model gateway. API credentials remain server-side."""
import httpx
from nova_api.config import settings

class AIProviderNotConfigured(RuntimeError):
    pass

class AIProviderError(RuntimeError):
    pass

def _endpoint() -> str:
    base = (settings.ai_base_url or "https://api.openai.com/v1").rstrip("/")
    return base if base.endswith("/chat/completions") else f"{base}/chat/completions"

def _extract_reply(payload: dict) -> str:
    try:
        content = payload["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise AIProviderError("The AI provider returned an unsupported response.") from exc
    if isinstance(content, list):
        content = "".join(
            part.get("text", "") for part in content if isinstance(part, dict)
        )
    if not isinstance(content, str) or not content.strip():
        raise AIProviderError("The AI provider returned an empty response.")
    return content.strip()

async def generate_reply(messages: list[dict[str, str]]) -> str:
    if settings.ai_provider.casefold() not in {"openai", "openai_compatible"}:
        raise AIProviderNotConfigured("Configure an OpenAI-compatible AI provider on the server.")
    if not settings.ai_api_key:
        raise AIProviderNotConfigured("The server-side AI API key is not configured.")
    body = {
        "model": settings.ai_model,
        "messages": [
            {"role": "system", "content": (
                "You are NOVA BRAIN, a careful multi-agent assistant. "
                "Explain plans clearly. Never claim an external action was executed. "
                "Ask for human confirmation before purchases, payments, deletion, "
                "publishing, sending messages, or changing permissions."
            )},
            *messages,
        ],
        "temperature": 0.3,
    }
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(45.0, connect=10.0)) as client:
            response = await client.post(
                _endpoint(),
                headers={"Authorization": f"Bearer {settings.ai_api_key}"},
                json=body,
            )
            response.raise_for_status()
            return _extract_reply(response.json())
    except httpx.HTTPStatusError as exc:
        raise AIProviderError(
            f"AI provider request failed with HTTP {exc.response.status_code}."
        ) from exc
    except (httpx.HTTPError, ValueError) as exc:
        raise AIProviderError("Could not complete the AI provider request.") from exc
