"""Authenticated chat with user-scoped persistent conversation memory.

Compatibility: ``POST /chat`` takes ``{messages, conversation_id?}``
and returns ``{reply, model, conversation_id}``; stored history is the
source of truth, so assistant turns cannot be forged into a conversation.
Natural-language turns may be handled locally (quick reply, VAX
inspection, training-lab lab scan, secret refusal) before any AI provider.
"""
import math
from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from vax_api.config import settings
from vax_api.db import get_db
from vax_api.models import AuditEvent, ChatMessage, Conversation, User, VaultSecret
from vax_api.schemas import chat as chat_schemas
from vax_api.schemas.chat import (
    BulkConversationDeleteRequest,
    BulkConversationDeleteResponse,
    ChatContextInfo,
    ChatRequest,
    ChatResponse,
    ContextPreviewResponse,
    ConversationCreateRequest,
    ConversationDuplicateRequest,
    ConversationDuplicateResponse,
    ConversationExportMessage,
    ConversationExportResponse,
    ConversationRenameRequest,
    ConversationStatsResponse,
    ConversationTruncateRequest,
    ConversationTruncateResponse,
    TitleSuggestionRequest,
    TitleSuggestionResponse,
)
from vax_api.services import chat_agent, preferences as preference_service
from vax_api.services.dependencies import current_user
from vax_api.services.llm import (
    AIProviderError,
    AIProviderNotConfigured,
    build_context,
    derive_conversation_title,
    derive_title_from_messages,
    generate_reply,
    provider_status,
    redact_sensitive,
)
from vax_api.services.memory import context_block, normalize_text, tokenize
from vax_api.services.vault import decrypt_secret

router = APIRouter()

# Stored turns examined when assembling context.
STORED_CONTEXT_SCAN = 200
MEMORY_CONTEXT_MAX_CHARS = 6000
PREVIEW_CHARS = 140
_DEFAULT_TITLES = {"", "New conversation", "محادثة جديدة"}
_SYSTEM_BASE = (
    "You are VAX BRAIN, a careful assistant. Never claim an external "
    "action was executed. Ask for human confirmation before purchases, "
    "payments, deletion, publishing, sending messages, or changing "
    "permissions. You cannot execute external tools.")


def _own_conversation(db: Session, user: User,
                      conversation_id: UUID) -> Conversation:
    conversation = db.scalar(select(Conversation).where(
        Conversation.id == str(conversation_id),
        Conversation.user_id == user.id))
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    return conversation


def _audit(db: Session, user: User, event: str, conversation_id: str,
           **details) -> None:
    db.add(AuditEvent(user_id=user.id, event_type=event,
                      details={"conversation_id": conversation_id, **details}))


def _stored_messages(db: Session, conversation: Conversation,
                     limit: int = STORED_CONTEXT_SCAN) -> list[ChatMessage]:
    rows = db.scalars(
        select(ChatMessage)
        .where(ChatMessage.conversation_id == conversation.id)
        .order_by(ChatMessage.created_at.desc(), ChatMessage.id.desc())
        .limit(limit)).all()
    return list(reversed(rows))


def _provider_error(exc: Exception, status_code: int) -> HTTPException:
    headers = {"X-VAX-Error-Category": getattr(exc, "category", "provider_error"),
               "X-VAX-Error-Retryable": str(bool(
                   getattr(exc, "retryable", False))).lower()}
    retry_after = getattr(exc, "retry_after", None)
    if retry_after:
        headers["Retry-After"] = str(max(1, math.ceil(retry_after)))
    return HTTPException(status_code=status_code, detail=str(exc),
                         headers=headers)


def _memory_context(db: Session, user: User, query: str, *,
                    include: bool, limit: int) -> str:
    """Relevant long-term memory, capped at a line boundary."""
    if not include or limit <= 0:
        return ""
    block = context_block(db, user.id, query=query, limit=limit)
    if len(block) <= MEMORY_CONTEXT_MAX_CHARS:
        return block
    cut = block[:MEMORY_CONTEXT_MAX_CHARS].rsplit("\n", 1)[0]
    return cut + "\n[... memory truncated ...]"


def _preview(content: str, width: int = PREVIEW_CHARS) -> str:
    text = " ".join(redact_sensitive(content or "").split())
    return text if len(text) <= width else text[:width].rsplit(" ", 1)[0] + "…"


def _snippet(content: str, query: str, width: int = 180) -> str:
    text = " ".join(redact_sensitive(content or "").split())
    lowered = text.casefold()
    positions = [lowered.find(term) for term in tokenize(query)]
    positions = [pos for pos in positions if pos >= 0]
    if not positions or len(text) <= width:
        return _preview(text, width)
    start = max(0, min(positions) - width // 3)
    piece = text[start:start + width]
    return ("…" if start else "") + piece + \
        ("…" if start + width < len(text) else "")


def _matches(text: str, normalized_query: str, terms: list[str]) -> bool:
    normalized = normalize_text(text or "")
    if normalized_query and normalized_query in normalized:
        return True
    return bool(terms) and all(term in normalized for term in terms)


def _stats(db: Session, conversations: list[Conversation]) -> dict:
    """Message counts + last message per conversation, two queries."""
    ids = [row.id for row in conversations]
    if not ids:
        return {}
    counts = dict(db.execute(
        select(ChatMessage.conversation_id, func.count(ChatMessage.id))
        .where(ChatMessage.conversation_id.in_(ids))
        .group_by(ChatMessage.conversation_id)).all())
    ranked = select(
        ChatMessage.conversation_id, ChatMessage.role, ChatMessage.content,
        ChatMessage.created_at,
        func.row_number().over(
            partition_by=ChatMessage.conversation_id,
            order_by=(ChatMessage.created_at.desc(),
                      ChatMessage.id.desc())).label("rn"),
    ).where(ChatMessage.conversation_id.in_(ids)).subquery()
    last = {row.conversation_id: row for row in db.execute(
        select(ranked).where(ranked.c.rn == 1)).all()}
    return {cid: {"message_count": int(counts.get(cid, 0)),
                  "last": last.get(cid)} for cid in ids}


def _summary(conversation: Conversation, stats: dict | None = None) -> dict:
    entry = (stats or {}).get(conversation.id, {})
    last = entry.get("last")
    return {
        "id": conversation.id,
        "title": conversation.title,
        "created_at": conversation.created_at.isoformat()
        if conversation.created_at else None,
        "updated_at": conversation.updated_at.isoformat()
        if conversation.updated_at else None,
        "message_count": entry.get("message_count"),
        "last_role": last.role if last else None,
        "last_message_preview": _preview(last.content) if last else None,
        "last_message_at": last.created_at.isoformat()
        if last and last.created_at else None,
    }


def _user_secret(db: Session, user: User) -> VaultSecret | None:
    return db.scalar(select(VaultSecret).where(
        VaultSecret.user_id == user.id,
        VaultSecret.provider == settings.ai_provider,
        VaultSecret.label == "default",
        VaultSecret.is_active.is_(True)))


@router.get("/chat/provider")
def chat_provider(user: User = Depends(current_user),
                  db: Session = Depends(get_db)):
    """Provider readiness without exposing any credential material."""
    return provider_status(user_key_present=_user_secret(db, user) is not None)


@router.post("/chat", response_model=ChatResponse)
async def chat(payload: ChatRequest, user: User = Depends(current_user),
               db: Session = Depends(get_db)) -> ChatResponse:
    latest = payload.messages[-1]
    # Saved preferences supply defaults; explicit values win.
    saved = preference_service.get_preferences(db, user)
    if "context_messages" not in payload.model_fields_set:
        payload.context_messages = int(saved.get(
            "chat_context_messages", payload.context_messages))
    if "include_memory" not in payload.model_fields_set:
        payload.include_memory = bool(saved.get(
            "memory_enabled", payload.include_memory))
    if latest.role != "user":
        raise HTTPException(
            status_code=422,
            detail="The last chat message must be from the user.")
    conversation = None
    stored_count = 0
    if payload.conversation_id is not None:
        conversation = _own_conversation(db, user, payload.conversation_id)
        stored = _stored_messages(db, conversation)
        stored_count = len(stored)
        history = [{"role": m.role, "content": m.content} for m in stored]
        history.append({"role": "user", "content": latest.content})
        # The new user turn always rides along.
        max_messages = payload.context_messages + 1
    elif payload.use_client_history:
        history = [{"role": m.role, "content": m.content}
                   for m in payload.messages]
        max_messages = payload.context_messages
    else:
        history = [{"role": "user", "content": latest.content}]
        max_messages = payload.context_messages
    context = build_context(
        history, max_messages=max_messages,
        max_tokens=payload.context_token_budget,
        summarize=payload.summarize_context)

    secret = _user_secret(db, user)
    user_key = None
    if secret is not None:
        try:
            user_key = decrypt_secret(secret.encrypted_value)
        except ValueError as exc:
            raise HTTPException(
                status_code=503,
                detail="Stored provider credential cannot be decrypted; "
                       "check VAX_VAULT_ENCRYPTION_KEY.",
                headers={"X-VAX-Error-Category": "credential",
                         "X-VAX-Error-Retryable": "false"}) from exc
    memory_context = _memory_context(
        db, user, latest.content, include=payload.include_memory,
        limit=payload.memory_limit)
    system_prompt = (_SYSTEM_BASE + "\n\n" + memory_context) \
        if memory_context else None
    local = chat_agent.handle_local_turn(db, user, latest.content)
    if local is not None:
        reply = local["reply"]
    else:
        if len(latest.content) > settings.ai_max_input_chars:
            raise HTTPException(status_code=413, detail="Message exceeds the per-request AI input limit.")
        day_ago = datetime.now(timezone.utc) - timedelta(hours=24)
        used_today = db.scalar(select(func.count(ChatMessage.id)).join(
            Conversation, ChatMessage.conversation_id == Conversation.id).where(
                Conversation.user_id == user.id, ChatMessage.role == "user",
                ChatMessage.created_at >= day_ago)) or 0
        if used_today >= settings.ai_daily_request_limit:
            raise HTTPException(status_code=429,
                detail={"code": "ai_daily_quota_exceeded",
                        "message": "Your rolling 24-hour AI request allowance is exhausted.",
                        "limit": settings.ai_daily_request_limit,
                        "used": used_today},
                headers={"Retry-After": "3600"})
        try:
            reply = await generate_reply(
                context["messages"], api_key=user_key,
                system_prompt=system_prompt)
        except AIProviderNotConfigured as exc:
            raise _provider_error(exc, 503) from exc
        except AIProviderError as exc:
            raise _provider_error(exc, 502) from exc

    now = datetime.now(timezone.utc)
    created = conversation is None
    if created:
        title = payload.title or derive_title_from_messages(history)
        conversation = Conversation(user_id=user.id, title=title,
                                    updated_at=now)
        db.add(conversation)
        db.flush()
        _audit(db, user, "conversation.created", conversation.id)
    elif conversation.title in _DEFAULT_TITLES and stored_count == 0:
        conversation.title = payload.title or \
            derive_conversation_title(latest.content)
    conversation.updated_at = now
    if created and payload.use_client_history:
        for offset, message in enumerate(payload.messages):
            db.add(ChatMessage(
                conversation_id=conversation.id, role=message.role,
                content=message.content,
                created_at=now + timedelta(microseconds=offset)))
        reply_at = now + timedelta(microseconds=len(payload.messages))
    else:
        db.add(ChatMessage(conversation_id=conversation.id, role="user",
                           content=latest.content, created_at=now))
        reply_at = now + timedelta(microseconds=1)
    db.add(ChatMessage(conversation_id=conversation.id, role="assistant",
                       content=reply, created_at=reply_at))
    db.commit()
    info = ChatContextInfo(
        stored_messages=context["stored_messages"],
        included_messages=context["included_messages"],
        summarized_messages=context["summarized_messages"],
        dropped_messages=context["dropped_messages"],
        estimated_tokens=context["estimated_tokens"],
        token_budget=payload.context_token_budget,
        truncated=context["truncated"],
        memory_included=bool(memory_context),
        memory_chars=len(memory_context))
    return ChatResponse(reply=reply, model=settings.ai_model,
                        conversation_id=UUID(str(conversation.id)),
                        title=conversation.title, context=info)


@router.post("/conversations", status_code=status.HTTP_201_CREATED)
def create_conversation(payload: ConversationCreateRequest,
                        user: User = Depends(current_user),
                        db: Session = Depends(get_db)):
    """Start an empty conversation (title derived on its first chat)."""
    now = datetime.now(timezone.utc)
    conversation = Conversation(
        user_id=user.id, title=payload.title or "New conversation",
        created_at=now, updated_at=now)
    db.add(conversation)
    db.flush()
    _audit(db, user, "conversation.created", conversation.id, empty=True)
    db.commit()
    db.refresh(conversation)
    return _summary(conversation, _stats(db, [conversation]))


@router.get("/conversations")
def list_conversations(
        q: str = Query(default="", max_length=200),
        limit: int = Query(default=100, ge=1, le=100),
        offset: int = Query(default=0, ge=0, le=10_000),
        sort: Literal["updated", "created", "title"] = "updated",
        user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Bare list as before, enriched with counts/previews; ``q`` searches
    titles and message text with Arabic normalization."""
    order = {"updated": Conversation.updated_at.desc(),
             "created": Conversation.created_at.desc(),
             "title": Conversation.title.asc()}[sort]
    query = select(Conversation).where(Conversation.user_id == user.id)
    if not q.strip():
        rows = db.scalars(query.order_by(order)
                          .limit(limit).offset(offset)).all()
    else:
        rows = db.scalars(query.order_by(order).limit(500)).all()
        normalized, terms = normalize_text(q).strip(), tokenize(q)
        matched = {row.id for row in rows
                   if _matches(row.title, normalized, terms)}
        if rows:
            messages = db.scalars(
                select(ChatMessage)
                .where(ChatMessage.conversation_id.in_(
                    [row.id for row in rows]))
                .order_by(ChatMessage.created_at.desc())
                .limit(5000)).all()
            matched |= {m.conversation_id for m in messages
                        if _matches(m.content, normalized, terms)}
        rows = [row for row in rows if row.id in matched][offset:offset + limit]
    stats = _stats(db, list(rows))
    return [_summary(row, stats) for row in rows]


@router.get("/conversations/search")
def search_conversations(
        q: str = Query(min_length=1, max_length=200),
        limit: int = Query(default=20, ge=1, le=100),
        user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Title/message hits with redacted snippets, Arabic-normalized."""
    normalized, terms = normalize_text(q).strip(), tokenize(q)
    if not normalized:
        raise HTTPException(status_code=422, detail="Search query is empty.")
    conversations = db.scalars(
        select(Conversation).where(Conversation.user_id == user.id)
        .order_by(Conversation.updated_at.desc()).limit(500)).all()
    by_id = {row.id: row for row in conversations}
    hits: list[dict] = []
    for row in conversations:
        if _matches(row.title, normalized, terms):
            hits.append({"conversation_id": row.id, "title": row.title,
                         "matched_in": "title", "role": None,
                         "snippet": _snippet(row.title, q),
                         "created_at": None,
                         "updated_at": row.updated_at.isoformat()})
    if conversations:
        messages = db.scalars(
            select(ChatMessage)
            .where(ChatMessage.conversation_id.in_(list(by_id)))
            .order_by(ChatMessage.created_at.desc()).limit(5000)).all()
        per_conversation: dict[str, int] = {}
        for message in messages:
            if per_conversation.get(message.conversation_id, 0) >= 3:
                continue
            if not _matches(message.content, normalized, terms):
                continue
            per_conversation[message.conversation_id] = \
                per_conversation.get(message.conversation_id, 0) + 1
            owner = by_id[message.conversation_id]
            hits.append({
                "conversation_id": owner.id, "title": owner.title,
                "matched_in": "message", "role": message.role,
                "snippet": _snippet(message.content, q),
                "created_at": message.created_at.isoformat()
                if message.created_at else None,
                "updated_at": owner.updated_at.isoformat()})
    # Title hits were collected first (newest conversation first), then
    # message hits (newest message first); that order is intentional.
    return {"query": q, "normalized_query": normalized, "terms": terms,
            "count": min(len(hits), limit), "total": len(hits),
            "hits": hits[:limit]}


@router.get("/conversations/stats",
            response_model=ConversationStatsResponse)
def conversation_stats(user: User = Depends(current_user),
                       db: Session = Depends(get_db)):
    """Aggregates over the caller's conversations; no message bodies."""
    conversations = db.scalars(
        select(Conversation).where(Conversation.user_id == user.id)).all()
    if not conversations:
        return ConversationStatsResponse()
    ids = [row.id for row in conversations]
    per_conversation = dict(db.execute(
        select(ChatMessage.conversation_id, func.count(ChatMessage.id))
        .where(ChatMessage.conversation_id.in_(ids))
        .group_by(ChatMessage.conversation_id)).all())
    by_role = dict(db.execute(
        select(ChatMessage.role, func.count(ChatMessage.id))
        .where(ChatMessage.conversation_id.in_(ids))
        .group_by(ChatMessage.role)).all())
    total_chars = db.scalar(
        select(func.coalesce(func.sum(func.length(ChatMessage.content)), 0))
        .where(ChatMessage.conversation_id.in_(ids))) or 0
    week_ago = datetime.now(timezone.utc) - timedelta(days=7)
    recent_messages = db.scalar(
        select(func.count(ChatMessage.id)).where(
            ChatMessage.conversation_id.in_(ids),
            ChatMessage.created_at >= week_ago)) or 0
    total_messages = sum(per_conversation.values())
    last_activity = max(
        (row.updated_at for row in conversations if row.updated_at),
        default=None)
    return ConversationStatsResponse(
        total_conversations=len(conversations),
        empty_conversations=sum(
            1 for row in conversations
            if per_conversation.get(row.id, 0) == 0),
        total_messages=total_messages,
        user_messages=int(by_role.get("user", 0)),
        assistant_messages=int(by_role.get("assistant", 0)),
        total_chars=int(total_chars),
        average_messages_per_conversation=round(
            total_messages / len(conversations), 2),
        average_message_chars=round(
            int(total_chars) / total_messages, 2) if total_messages else 0.0,
        longest_conversation_messages=max(per_conversation.values(),
                                          default=0),
        conversations_last_7_days=sum(
            1 for row in conversations
            if row.created_at and _aware(row.created_at) >= week_ago),
        messages_last_7_days=int(recent_messages),
        last_activity_at=last_activity.isoformat() if last_activity else None)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


@router.get("/conversations/{conversation_id}")
def get_conversation(conversation_id: UUID,
                     user: User = Depends(current_user),
                     db: Session = Depends(get_db)):
    conversation = _own_conversation(db, user, conversation_id)
    result = _summary(conversation, _stats(db, [conversation]))
    first = db.scalar(select(ChatMessage).where(
        ChatMessage.conversation_id == conversation.id)
        .order_by(ChatMessage.created_at, ChatMessage.id).limit(1))
    result["first_message_at"] = first.created_at.isoformat() \
        if first and first.created_at else None
    return result


@router.patch("/conversations/{conversation_id}")
def rename_conversation(conversation_id: UUID,
                        payload: ConversationRenameRequest,
                        user: User = Depends(current_user),
                        db: Session = Depends(get_db)):
    conversation = _own_conversation(db, user, conversation_id)
    conversation.title = payload.title
    conversation.updated_at = datetime.now(timezone.utc)
    _audit(db, user, "conversation.renamed", conversation.id)
    db.commit()
    db.refresh(conversation)
    return _summary(conversation, _stats(db, [conversation]))


@router.post("/conversations/{conversation_id}/title/suggest",
             response_model=TitleSuggestionResponse)
def suggest_title(conversation_id: UUID, payload: TitleSuggestionRequest,
                  user: User = Depends(current_user),
                  db: Session = Depends(get_db)):
    """Derive a title from the first turns locally; optionally apply it."""
    conversation = _own_conversation(db, user, conversation_id)
    rows = db.scalars(select(ChatMessage).where(
        ChatMessage.conversation_id == conversation.id)
        .order_by(ChatMessage.created_at, ChatMessage.id).limit(10)).all()
    suggested = derive_title_from_messages(
        [{"role": m.role, "content": m.content} for m in rows],
        max_length=payload.max_length)
    current = conversation.title
    if payload.apply:
        conversation.title = suggested
        conversation.updated_at = datetime.now(timezone.utc)
        _audit(db, user, "conversation.renamed", conversation.id,
               suggested=True)
        db.commit()
    return TitleSuggestionResponse(
        conversation_id=UUID(str(conversation.id)), current_title=current,
        suggested_title=suggested, applied=payload.apply,
        based_on_messages=len(rows))


@router.get("/conversations/{conversation_id}/context",
            response_model=ContextPreviewResponse)
def preview_context(
        conversation_id: UUID,
        context_messages: int = Query(default=19, ge=1, le=60),
        context_token_budget: int = Query(default=6000, ge=256, le=32_000),
        summarize_context: bool = True,
        include_memory: bool = True,
        memory_limit: int = Query(default=8, ge=0, le=20),
        include_messages: bool = False,
        user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Show the context window a chat call would send; no AI call."""
    conversation = _own_conversation(db, user, conversation_id)
    stored = _stored_messages(db, conversation)
    history = [{"role": m.role, "content": m.content} for m in stored]
    if history:
        context = build_context(history, max_messages=context_messages,
                                max_tokens=context_token_budget,
                                summarize=summarize_context)
    else:
        context = {"messages": [], "summary": None, "stored_messages": 0,
                   "included_messages": 0, "summarized_messages": 0,
                   "dropped_messages": 0, "estimated_tokens": 0,
                   "truncated": False}
    last_user = next((m.content for m in reversed(stored)
                      if m.role == "user"), conversation.title)
    memory_context = _memory_context(db, user, last_user,
                                     include=include_memory,
                                     limit=memory_limit)
    included = []
    if include_messages:
        verbatim = context["messages"][1:] if context["summary"] \
            else context["messages"]
        included = [{"role": m["role"], "content": m["content"],
                     "created_at": "", "id": None} for m in verbatim]
    return ContextPreviewResponse(
        conversation_id=UUID(str(conversation.id)),
        title=conversation.title,
        context=ChatContextInfo(
            stored_messages=context["stored_messages"],
            included_messages=context["included_messages"],
            summarized_messages=context["summarized_messages"],
            dropped_messages=context["dropped_messages"],
            estimated_tokens=context["estimated_tokens"],
            token_budget=context_token_budget,
            truncated=context["truncated"],
            memory_included=bool(memory_context),
            memory_chars=len(memory_context)),
        summary=context["summary"], included=included,
        memory_context=memory_context or None)


@router.get("/conversations/{conversation_id}/messages")
def get_conversation_messages(
        conversation_id: UUID,
        limit: int = Query(default=500, ge=1, le=500),
        offset: int = Query(default=0, ge=0, le=100_000),
        order: Literal["asc", "desc"] = "asc",
        q: str = Query(default="", max_length=200),
        role: Literal["", "user", "assistant"] = "",
        user: User = Depends(current_user), db: Session = Depends(get_db)):
    conversation = _own_conversation(db, user, conversation_id)
    if q.strip() or role:
        rows = _stored_messages(db, conversation, limit=2000)
        normalized, terms = normalize_text(q).strip(), tokenize(q)
        rows = [m for m in rows
                if (not role or m.role == role)
                and (not q.strip() or _matches(m.content, normalized, terms))]
        if order == "desc":
            rows.reverse()
        rows = rows[offset:offset + limit]
    else:
        direction = (ChatMessage.created_at.asc(), ChatMessage.id.asc()) \
            if order == "asc" else (ChatMessage.created_at.desc(),
                                    ChatMessage.id.desc())
        rows = db.scalars(select(ChatMessage).where(
            ChatMessage.conversation_id == conversation.id)
            .order_by(*direction).limit(limit).offset(offset)).all()
    return [{"id": m.id, "role": m.role, "content": m.content,
             "created_at": m.created_at.isoformat()} for m in rows]


@router.delete("/conversations/{conversation_id}",
               status_code=status.HTTP_204_NO_CONTENT)
def delete_conversation(conversation_id: UUID,
                        user: User = Depends(current_user),
                        db: Session = Depends(get_db)):
    conversation = _own_conversation(db, user, conversation_id)
    _audit(db, user, "conversation.deleted", conversation.id)
    db.delete(conversation)
    db.commit()
    return None


@router.post("/conversations/bulk-delete",
             response_model=BulkConversationDeleteResponse)
def bulk_delete_conversations(
        payload: BulkConversationDeleteRequest,
        user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Delete several own conversations; foreign/missing ids are counted,
    never revealed or touched."""
    wanted = [str(item) for item in payload.conversation_ids]
    rows = db.scalars(select(Conversation).where(
        Conversation.id.in_(wanted),
        Conversation.user_id == user.id)).all()
    deleted_ids = []
    for row in rows:
        _audit(db, user, "conversation.deleted", row.id, bulk=True)
        deleted_ids.append(UUID(str(row.id)))
        db.delete(row)
    db.commit()
    return BulkConversationDeleteResponse(
        deleted=len(deleted_ids),
        not_found=len(wanted) - len(deleted_ids),
        deleted_ids=deleted_ids)


@router.post("/conversations/{conversation_id}/duplicate",
             response_model=ConversationDuplicateResponse,
             status_code=status.HTTP_201_CREATED)
def duplicate_conversation(conversation_id: UUID,
                           payload: ConversationDuplicateRequest,
                           user: User = Depends(current_user),
                           db: Session = Depends(get_db)):
    """Copy a conversation so a thread can branch without losing it."""
    source = _own_conversation(db, user, conversation_id)
    total = db.scalar(select(func.count(ChatMessage.id)).where(
        ChatMessage.conversation_id == source.id)) or 0
    query = select(ChatMessage).where(
        ChatMessage.conversation_id == source.id)
    if payload.latest_only:
        rows = list(reversed(db.scalars(query.order_by(
            ChatMessage.created_at.desc(), ChatMessage.id.desc())
            .limit(payload.max_messages)).all()))
    else:
        rows = db.scalars(query.order_by(
            ChatMessage.created_at, ChatMessage.id)
            .limit(payload.max_messages)).all()
    now = datetime.now(timezone.utc)
    title = payload.title or f"{source.title} (copy)"[:120]
    clone = Conversation(user_id=user.id, title=title,
                         created_at=now, updated_at=now)
    db.add(clone)
    db.flush()
    for offset, message in enumerate(rows):
        db.add(ChatMessage(
            conversation_id=clone.id, role=message.role,
            content=message.content,
            created_at=now + timedelta(microseconds=offset)))
    _audit(db, user, "conversation.duplicated", clone.id,
           source_conversation_id=source.id, copied_messages=len(rows))
    db.commit()
    return ConversationDuplicateResponse(
        id=UUID(str(clone.id)),
        source_conversation_id=UUID(str(source.id)), title=title,
        copied_messages=len(rows), source_messages=int(total),
        truncated=int(total) > len(rows))


@router.get("/conversations/{conversation_id}/export",
            response_model=ConversationExportResponse)
def export_conversation(
        conversation_id: UUID,
        format: Literal["json", "markdown"] = "json",
        redact: bool = False,
        limit: int = Query(default=500, ge=1, le=1000),
        user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Export one own conversation as JSON data or a markdown document."""
    conversation = _own_conversation(db, user, conversation_id)
    rows = db.scalars(select(ChatMessage).where(
        ChatMessage.conversation_id == conversation.id)
        .order_by(ChatMessage.created_at, ChatMessage.id)
        .limit(limit)).all()
    messages = [ConversationExportMessage(
        role=row.role,
        content=redact_sensitive(row.content) if redact else row.content,
        created_at=row.created_at.isoformat() if row.created_at else None)
        for row in rows]
    markdown = None
    if format == "markdown":
        lines = [f"# {conversation.title}", ""]
        for message in messages:
            speaker = "User" if message.role == "user" else "VAX"
            lines += [f"## {speaker}", "", message.content, ""]
        markdown = "\n".join(lines).rstrip() + "\n"
    _audit(db, user, "conversation.exported", conversation.id,
           format=format, messages=len(messages), redacted=redact)
    db.commit()
    return ConversationExportResponse(
        conversation_id=UUID(str(conversation.id)),
        title=conversation.title, format=format,
        exported_at=datetime.now(timezone.utc).isoformat(),
        message_count=len(messages), redacted=redact,
        messages=messages if format == "json" else [],
        markdown=markdown)


@router.post("/conversations/{conversation_id}/truncate",
             response_model=ConversationTruncateResponse)
def truncate_conversation(conversation_id: UUID,
                          payload: ConversationTruncateRequest,
                          user: User = Depends(current_user),
                          db: Session = Depends(get_db)):
    """Drop all but the newest ``keep_last`` messages (owner only)."""
    conversation = _own_conversation(db, user, conversation_id)
    rows = db.scalars(select(ChatMessage).where(
        ChatMessage.conversation_id == conversation.id)
        .order_by(ChatMessage.created_at, ChatMessage.id)).all()
    excess = rows[:-payload.keep_last] if payload.keep_last else list(rows)
    for row in excess:
        db.delete(row)
    conversation.updated_at = datetime.now(timezone.utc)
    _audit(db, user, "conversation.truncated", conversation.id,
           removed_messages=len(excess), kept_messages=len(rows) - len(excess))
    db.commit()
    return ConversationTruncateResponse(
        conversation_id=UUID(str(conversation.id)),
        kept_messages=len(rows) - len(excess),
        removed_messages=len(excess))


def _message_dicts(db: Session, conversation: Conversation,
                   limit: int = 1000) -> list[dict]:
    rows = db.scalars(select(ChatMessage).where(
        ChatMessage.conversation_id == conversation.id)
        .order_by(ChatMessage.created_at, ChatMessage.id).limit(limit)).all()
    return [{"role": row.role, "content": row.content, "created_at":
             row.created_at.isoformat() if row.created_at else None}
            for row in rows]


@router.get("/conversations/{conversation_id}/digest",
            response_model=chat_schemas.ConversationDigestResponse)
def conversation_digest(conversation_id: UUID, keyword_limit: int = Query(
        default=10, ge=1, le=50), user: User = Depends(current_user),
        db: Session = Depends(get_db)):
    """Local digest (keywords/questions/actions/tone/summary) from
    stored messages only; no provider call, foreign ids read as 404."""
    conversation = _own_conversation(db, user, conversation_id)
    data = chat_schemas.conversation_digest_data(_message_dicts(db, conversation),
                                    keyword_limit=keyword_limit)
    return chat_schemas.ConversationDigestResponse(
        conversation_id=UUID(str(conversation.id)), title=conversation.title,
        **data)


@router.get("/conversations/{conversation_id}/title/candidates",
            response_model=chat_schemas.TitleCandidatesResponse)
def conversation_title_candidates(conversation_id: UUID,
                                  limit: int = Query(default=5, ge=1, le=10),
                                  max_length: int = Query(default=60, ge=10, le=120),
                                  user: User = Depends(current_user),
                                  db: Session = Depends(get_db)):
    """Alternative titles derived locally; nothing is renamed here."""
    conversation = _own_conversation(db, user, conversation_id)
    messages = _message_dicts(db, conversation, limit=50)
    return chat_schemas.TitleCandidatesResponse(
        conversation_id=UUID(str(conversation.id)), based_on_messages=len(messages),
        current_title=conversation.title,
        candidates=chat_schemas.title_candidates(messages, limit=limit,
                                    max_length=max_length))


@router.get("/chat/activity", response_model=chat_schemas.ConversationActivityResponse)
def chat_activity(days: int = Query(default=14, ge=1, le=90),
                  user: User = Depends(current_user), db: Session = Depends(get_db)):
    """The caller's message activity per day/hour (UTC, zero-filled)."""
    since = datetime.now(timezone.utc) - timedelta(days=days)
    stamps = db.scalars(select(ChatMessage.created_at).join(
        Conversation, ChatMessage.conversation_id == Conversation.id).where(
        Conversation.user_id == user.id, ChatMessage.created_at >= since)).all()
    daily = [chat_schemas.ActivityDay(**bucket) for bucket in
             chat_schemas.activity_buckets(list(stamps), days=days)]
    busiest = max(daily, key=lambda day: day.count, default=None)
    return chat_schemas.ConversationActivityResponse(
        days=days, total_messages=len(stamps),
        active_days=sum(1 for day in daily if day.count),
        busiest_day=busiest if busiest and busiest.count else None,
        daily=daily, hourly=chat_schemas.hourly_activity(list(stamps)))


@router.get("/usage")
def usage_quota(user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Per-account rolling 24-hour AI request budget; no prompt content is exposed."""
    since = datetime.now(timezone.utc) - timedelta(hours=24)
    used = db.scalar(select(func.count(ChatMessage.id)).join(
        Conversation, ChatMessage.conversation_id == Conversation.id).where(
            Conversation.user_id == user.id, ChatMessage.role == "user",
            ChatMessage.created_at >= since)) or 0
    return {"window": "rolling_24h", "limit": settings.ai_daily_request_limit,
            "used": used, "remaining": max(0, settings.ai_daily_request_limit - used),
            "max_input_characters": settings.ai_max_input_chars}
