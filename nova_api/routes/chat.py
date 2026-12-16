"""Authenticated chat with user-scoped persistent conversation memory.

Compatibility: ``POST /chat`` still takes ``{messages, conversation_id?}``
and returns ``{reply, model, conversation_id}`` (plus additive ``title``
and ``context``); provider failures still map to 503 (not configured) /
502 (provider error), now with ``X-NOVA-Error-Category`` /
``X-NOVA-Error-Retryable`` / ``Retry-After`` headers.  Stored history
remains the source of truth when ``conversation_id`` is given: client
messages other than the last user turn are ignored, so assistant turns
cannot be forged into a stored conversation.
"""
import math
from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from nova_api.config import settings
from nova_api.db import get_db
from nova_api.models import AuditEvent, ChatMessage, Conversation, User, VaultSecret
from nova_api.schemas.chat import (
    ChatContextInfo,
    ChatRequest,
    ChatResponse,
    ContextPreviewResponse,
    ConversationCreateRequest,
    ConversationRenameRequest,
    TitleSuggestionRequest,
    TitleSuggestionResponse,
)
from nova_api.services.dependencies import current_user
from nova_api.services.llm import (
    AIProviderError,
    AIProviderNotConfigured,
    build_context,
    derive_conversation_title,
    derive_title_from_messages,
    generate_reply,
    provider_status,
    redact_sensitive,
)
from nova_api.services.memory import context_block, normalize_text, tokenize
from nova_api.services.vault import decrypt_secret

router = APIRouter()

# Stored turns examined when assembling context (older ones are folded
# into the local summary; the scan itself stays bounded).
STORED_CONTEXT_SCAN = 200
MEMORY_CONTEXT_MAX_CHARS = 6000
PREVIEW_CHARS = 140
_DEFAULT_TITLES = {"", "New conversation", "محادثة جديدة"}
_SYSTEM_BASE = (
    "You are NOVA BRAIN, a careful assistant. Never claim an external "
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
    headers = {"X-NOVA-Error-Category": getattr(exc, "category", "provider_error"),
               "X-NOVA-Error-Retryable": str(bool(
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
        # context_messages counts stored turns kept verbatim; the new
        # user turn always rides along (historical 19 + 1 behaviour).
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
                       "check NOVA_VAULT_ENCRYPTION_KEY.",
                headers={"X-NOVA-Error-Category": "credential",
                         "X-NOVA-Error-Retryable": "false"}) from exc
    memory_context = _memory_context(
        db, user, latest.content, include=payload.include_memory,
        limit=payload.memory_limit)
    system_prompt = (_SYSTEM_BASE + "\n\n" + memory_context) \
        if memory_context else None
    try:
        reply = await generate_reply(context["messages"], api_key=user_key,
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
