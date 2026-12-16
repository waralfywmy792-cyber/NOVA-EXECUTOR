"""Authenticated NOVA BRAIN text chat; no external actions are executed."""
from fastapi import APIRouter, HTTPException, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session
from nova_api.config import settings
from nova_api.db import get_db
from nova_api.models import VaultSecret, User
from nova_api.schemas.chat import ChatRequest, ChatResponse
from nova_api.services.dependencies import current_user
from nova_api.services.vault import decrypt_secret
from nova_api.services.llm import AIProviderError, AIProviderNotConfigured, generate_reply

router = APIRouter()

@router.post("/chat", response_model=ChatResponse)
async def chat(payload: ChatRequest, user: User = Depends(current_user), db: Session = Depends(get_db)) -> ChatResponse:
    secret = db.scalar(select(VaultSecret).where(
        VaultSecret.user_id == user.id, VaultSecret.provider == settings.ai_provider,
        VaultSecret.label == "default"
    ))
    user_key = None
    if secret is not None:
        try:
            user_key = decrypt_secret(secret.encrypted_value)
        except ValueError as exc:
            raise HTTPException(status_code=503, detail="Stored provider credential cannot be decrypted; check NOVA_VAULT_ENCRYPTION_KEY.") from exc
    try:
        reply = await generate_reply([message.model_dump() for message in payload.messages], api_key=user_key)
    except AIProviderNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except AIProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return ChatResponse(reply=reply, model=settings.ai_model)
