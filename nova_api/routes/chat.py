"""Authenticated chat with user-scoped persistent conversation memory."""
from datetime import datetime, timezone, timedelta
from uuid import UUID
from fastapi import APIRouter, HTTPException, Depends, status
from sqlalchemy import select
from sqlalchemy.orm import Session
from nova_api.config import settings
from nova_api.db import get_db
from nova_api.models import VaultSecret, User, Conversation, ChatMessage
from nova_api.schemas.chat import ChatRequest, ChatResponse
from nova_api.services.dependencies import current_user
from nova_api.services.vault import decrypt_secret
from nova_api.services.llm import AIProviderError, AIProviderNotConfigured, generate_reply
from nova_api.services.memory import context_block

router = APIRouter()

@router.post("/chat", response_model=ChatResponse)
async def chat(payload: ChatRequest, user: User = Depends(current_user), db: Session = Depends(get_db)) -> ChatResponse:
    latest = payload.messages[-1]
    if latest.role != "user":
        raise HTTPException(status_code=422, detail="The last chat message must be from the user.")
    conversation = None
    history = []
    if payload.conversation_id is not None:
        conversation = db.scalar(select(Conversation).where(
            Conversation.id == str(payload.conversation_id), Conversation.user_id == user.id
        ))
        if conversation is None:
            raise HTTPException(status_code=404, detail="Conversation not found.")
        stored = db.scalars(
            select(ChatMessage).where(ChatMessage.conversation_id == conversation.id)
            .order_by(ChatMessage.created_at.desc(), ChatMessage.id.desc()).limit(19)
        ).all()
        history = [{"role":m.role,"content":m.content} for m in reversed(stored)]
    history.append({"role":"user","content":latest.content})

    secret = db.scalar(select(VaultSecret).where(
        VaultSecret.user_id == user.id, VaultSecret.provider == settings.ai_provider,
        VaultSecret.label == "default", VaultSecret.is_active.is_(True)
    ))
    user_key = None
    if secret is not None:
        try:
            user_key = decrypt_secret(secret.encrypted_value)
        except ValueError as exc:
            raise HTTPException(status_code=503, detail="Stored provider credential cannot be decrypted; check NOVA_VAULT_ENCRYPTION_KEY.") from exc
    try:
        memory_context = context_block(db, user.id, query=latest.content)
        system_prompt = None
        if memory_context:
            system_prompt = (
                "You are NOVA BRAIN, a careful assistant. Never claim an external "
                "action was executed. Ask for human confirmation before purchases, "
                "payments, deletion, publishing, sending messages, or changing "
                "permissions. You cannot execute external tools.\n\n"
                + memory_context
            )
        reply = await generate_reply(history, api_key=user_key, system_prompt=system_prompt)
    except AIProviderNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except AIProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    now = datetime.now(timezone.utc)
    if conversation is None:
        conversation = Conversation(user_id=user.id, title=latest.content[:110], updated_at=now)
        db.add(conversation)
        db.flush()
    conversation.updated_at = now
    db.add(ChatMessage(conversation_id=conversation.id, role="user", content=latest.content, created_at=now))
    db.add(ChatMessage(conversation_id=conversation.id, role="assistant", content=reply, created_at=now + timedelta(microseconds=1)))
    db.commit()
    return ChatResponse(reply=reply, model=settings.ai_model, conversation_id=UUID(str(conversation.id)))

@router.get("/conversations")
def list_conversations(user: User = Depends(current_user), db: Session = Depends(get_db)):
    rows = db.scalars(select(Conversation).where(Conversation.user_id == user.id)
                      .order_by(Conversation.updated_at.desc()).limit(100)).all()
    return [{"id":x.id,"title":x.title,"updated_at":x.updated_at.isoformat()} for x in rows]

@router.get("/conversations/{conversation_id}/messages")
def get_conversation_messages(conversation_id: UUID, user: User = Depends(current_user), db: Session = Depends(get_db)):
    conversation = db.scalar(select(Conversation).where(
        Conversation.id == str(conversation_id), Conversation.user_id == user.id
    ))
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    messages = db.scalars(select(ChatMessage).where(ChatMessage.conversation_id == conversation.id)
                          .order_by(ChatMessage.created_at, ChatMessage.id).limit(500)).all()
    return [{"role":m.role,"content":m.content,"created_at":m.created_at.isoformat()} for m in messages]

@router.delete("/conversations/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_conversation(conversation_id: UUID, user: User = Depends(current_user), db: Session = Depends(get_db)):
    conversation = db.scalar(select(Conversation).where(
        Conversation.id == str(conversation_id), Conversation.user_id == user.id
    ))
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    db.delete(conversation)
    db.commit()
    return None
