"""Image turns for the chat: VAX sees the picture, text is stored."""
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from vax_api.config import settings
from vax_api.db import get_db
from vax_api.models import AuditEvent, ChatMessage, Conversation, User, VaultSecret
from vax_api.services import vision as vision_service
from vax_api.services.dependencies import current_user
from vax_api.services.llm import AIProviderError, AIProviderNotConfigured
from vax_api.services.vault import decrypt_secret

router = APIRouter()

class ChatImageRequest(BaseModel):
    image_base64: str = Field(min_length=16, max_length=4_500_000)
    question: str = Field(default="", max_length=1000)
    conversation_id: UUID | None = None


@router.post("/chat/image")
async def chat_image(payload: ChatImageRequest,
                     user: User = Depends(current_user),
                     db: Session = Depends(get_db)):
    """VAX sees an image: validate, ask the vision model, store the
    text turn only (the image bytes are never saved)."""
    try:
        data, mime = vision_service.decode_image(payload.image_base64)
    except vision_service.ImageError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    secret = _secret(db, user)
    user_key = None
    if secret is not None:
        try:
            user_key = decrypt_secret(secret.encrypted_value)
        except ValueError:
            user_key = None
    try:
        reply = await vision_service.describe_image(
            data, mime, payload.question, api_key=user_key)
    except AIProviderNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except AIProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    now = datetime.now(timezone.utc)
    if payload.conversation_id is not None:
        conversation = _own(db, user, payload.conversation_id)
    else:
        conversation = Conversation(
            user_id=user.id, title="صورة بعتها لـ VAX", updated_at=now)
        db.add(conversation)
        db.flush()
        db.add(AuditEvent(user_id=user.id, event_type="conversation.created", details={"conversation_id": conversation.id, "image": True}))
    conversation.updated_at = now
    asked = payload.question.strip() or "اوصف الصورة دي"
    db.add(ChatMessage(conversation_id=conversation.id, role="user",
                       content=f"[صورة] {asked}", created_at=now))
    db.add(ChatMessage(conversation_id=conversation.id, role="assistant",
                       content=reply,
                       created_at=now + timedelta(microseconds=1)))
    db.commit()
    return {"reply": reply, "conversation_id": conversation.id,
            "title": conversation.title, "image_type": mime}


def _own(db: Session, user: User, conversation_id: UUID) -> Conversation:
    conversation = db.scalar(select(Conversation).where(
        Conversation.id == str(conversation_id),
        Conversation.user_id == user.id))
    if conversation is None:
        raise HTTPException(status_code=404,
                            detail="Conversation not found.")
    return conversation


def _secret(db: Session, user: User) -> VaultSecret | None:
    return db.scalar(select(VaultSecret).where(
        VaultSecret.user_id == user.id,
        VaultSecret.provider == settings.ai_provider,
        VaultSecret.label == "default",
        VaultSecret.is_active.is_(True)))
