"""NOVA BRAIN text-chat endpoint; it does not execute external actions."""
from fastapi import APIRouter, HTTPException
from nova_api.config import settings
from nova_api.schemas.chat import ChatRequest, ChatResponse
from nova_api.services.llm import (
    AIProviderError, AIProviderNotConfigured, generate_reply,
)

router = APIRouter()

@router.post("/chat", response_model=ChatResponse)
async def chat(payload: ChatRequest) -> ChatResponse:
    try:
        reply = await generate_reply(
            [message.model_dump() for message in payload.messages]
        )
    except AIProviderNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except AIProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return ChatResponse(reply=reply, model=settings.ai_model)
