"""Image understanding for the chat: VAX sees the picture you send.

The browser compresses the image and posts base64; here we validate
type/size by magic bytes, then ask the configured provider's vision
model (Groq llama-4 scout/maverick by default) to describe/answer in
Arabic.  The image itself is never stored.
"""
from __future__ import annotations

import base64
import binascii

import httpx

from vax_api.config import settings
from vax_api.services.llm import (
    AIProviderError, AIProviderNotConfigured, AIProviderUnavailableError,
    SUPPORTED_PROVIDERS, _endpoint, _extract_reply, provider_error_for_status,
)

MAX_IMAGE_BYTES = 3 * 1024 * 1024
# Groq vision-capable models, best first; tried in order on
# model-not-found / quota so a free-tier limit never means silence.
# The Llama vision models were retired on Groq free/developer tiers
# (2026-07); qwen3.8-27b is Groq's current multimodal model.
_GROQ_VISION_MODELS = (
    "qwen/qwen3.8-27b",
    "meta-llama/llama-4-scout-17b-16e-instruct",
    "meta-llama/llama-4-maverick-17b-128e-instruct",
)
_MAGIC = (
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
)


class ImageError(ValueError):
    """The uploaded image is not usable; message is user-facing Arabic."""


def decode_image(raw: str) -> tuple[bytes, str]:
    """Decode base64 (or a data: URL) and sniff the real type."""
    text = (raw or "").strip()
    if text.startswith("data:"):
        text = text.split(",", 1)[-1]
    if not text:
        raise ImageError("الصورة موصلتش، جرب تبعتها تاني.")
    try:
        data = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ImageError("الصورة وصلت بايظة، جرب صورة تانية.") from exc
    if len(data) > MAX_IMAGE_BYTES:
        raise ImageError("الصورة أكبر من 3 ميجا بعد الضغط، "
                         "جرب صورة أصغر.")
    for magic, mime in _MAGIC:
        if data.startswith(magic):
            return data, mime
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return data, "image/webp"
    raise ImageError("النوع ده مش صورة أقدر أشوفها. ابعت JPG أو PNG "
                     "أو WebP.")


def _vision_models() -> list[str]:
    configured = (settings.ai_vision_model or "").strip()
    if configured:
        return [configured, *_GROQ_VISION_MODELS]
    if "groq.com" in (settings.ai_base_url or ""):
        return list(_GROQ_VISION_MODELS)
    return [settings.ai_model]


async def describe_image(data: bytes, mime: str, question: str = "",
                         api_key: str | None = None) -> str:
    """Ask the vision model about the image; Arabic answer."""
    if (settings.ai_provider or "").strip().casefold() \
            not in SUPPORTED_PROVIDERS:
        raise AIProviderNotConfigured(
            "الذكاء لسه مش متفعل على الخادم.")
    credential = (api_key or settings.ai_api_key or "").strip()
    if not credential:
        raise AIProviderNotConfigured(
            "مفتاح الذكاء لسه مش متسجل، فعّله الأول.")
    prompt = (question or "").strip() or \
        "اوصف الصورة دي بالتفصيل: إيه اللي فيها، الألوان، وأي كلام مكتوب فيها."
    encoded = base64.b64encode(data).decode()
    messages = [
        {"role": "system", "content":
         "انت VAX، مساعد ذكي بيرد باللهجة المصرية. شوف الصورة وجاوب "
         "على السؤال عنها بصدق ودقة، واقرا أي كلام مكتوب فيها. "
         "لو حاجة مش واضحة قول إنها مش واضحة، متخترعش."},
        {"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url",
             "image_url": {"url": f"data:{mime};base64,{encoded}"}},
        ]},
    ]
    models = _vision_models()
    last_error: Exception | None = None
    for index, model in enumerate(models):
        body = {"model": model, "temperature": 0.3, "messages": messages,
                "max_completion_tokens": 1024}
        try:
            timeout = httpx.Timeout(60.0, connect=10.0)
            async with httpx.AsyncClient(timeout=timeout) as client:
                response = await client.post(
                    _endpoint(), json=body,
                    headers={"Authorization": f"Bearer {credential}"})
                response.raise_for_status()
                return _extract_reply(response.json())
        except httpx.HTTPStatusError as exc:
            error = provider_error_for_status(
                exc.response.status_code, exc.response.headers)
            last_error = error
            if index + 1 < len(models) and (
                    error.retryable
                    or error.category in {"quota", "model_not_found",
                                          "bad_request"}):
                continue
            raise error from exc
        except (httpx.HTTPError, AIProviderError) as exc:
            last_error = exc
            if index + 1 < len(models):
                continue
            if isinstance(exc, AIProviderError):
                raise
            raise AIProviderUnavailableError(
                "معلش، مقدرتش أشوف الصورة دلوقتي، جرب تبعتها تاني.",
                category="unavailable", retryable=True) from exc
    raise AIProviderUnavailableError(
        "معلش، موديلات الصور مش متاحة دلوقتي، جرب بعد شوية.",
        category="unavailable", retryable=True)
