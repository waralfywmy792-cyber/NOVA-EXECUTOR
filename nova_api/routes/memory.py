"""Long-term memory endpoints: CRUD, ranked search, summary, relations.

Route order matters: literal ``/memory/search`` / ``/memory/summary``
(and graph/duplicates/stale/tags/categories/context/bulk) routes are
registered before ``/memory/{entry_id}`` so they are never swallowed
as an entry id.  Every endpoint is scoped to the authenticated user.

Compatibility: original paths, methods and response keys are unchanged;
filtering/pagination parameters and extra response keys (``total``,
``age_days``, ``snippet`` ...) are additive.  All ranking, Arabic
normalization and classification still come from
``nova_api.services.memory``; this module only adds route-level
filtering, aggregation and bulk/review operations on top of it.
"""
from collections import Counter
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from nova_api.db import get_db
from nova_api.models import AuditEvent, MemoryEntry, User
from nova_api.services import memory as memory_service
from nova_api.services.dependencies import current_user
from nova_api.services.llm import estimate_tokens, redact_sensitive
from nova_api.services.memory import MemoryError

router = APIRouter()

_SCAN_LIMIT = 2000          # rows examined for route-level aggregation
_RANKED_WINDOW = 200        # service cap for ranked search results
_STALE_DAYS = 90


class MemoryCreate(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    content: str = Field(min_length=1, max_length=8000)
    tags: list[str] = Field(default_factory=list)
    importance: int = Field(default=3, ge=1, le=5)
    pinned: bool = False


class MemoryUpdate(BaseModel):
    title: str | None = Field(default=None, max_length=160)
    content: str | None = Field(default=None, max_length=8000)
    tags: list[str] | None = None
    importance: int | None = Field(default=None, ge=1, le=5)
    pinned: bool | None = None


class MemoryBulkCreate(BaseModel):
    items: list[MemoryCreate] = Field(min_length=1, max_length=20)
    skip_duplicates: bool = False
    duplicate_threshold: float = Field(default=0.9, ge=0, le=1)


class MemoryPinRequest(BaseModel):
    pinned: bool


def _audit(db: Session, user: User, event: str, entry_id: str) -> None:
    db.add(AuditEvent(user_id=user.id, event_type=event,
                      details={"memory_id": entry_id}))
    db.commit()


def _own(db: Session, user: User, entry_id: str):
    entry = memory_service.get_memory(db, user.id, entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="Memory not found.")
    return entry


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return _aware(datetime.fromisoformat(value))
    except ValueError:
        return None


def _enrich(view: dict, *, now: datetime | None = None) -> dict:
    """Add age/staleness (same rule as the stale endpoint) to a view."""
    now = now or datetime.now(timezone.utc)
    updated = _parse_iso(view.get("updated_at"))
    age = max(0.0, (now - updated).total_seconds() / 86400) if updated else 0.0
    view["age_days"] = round(age, 1)
    view["is_stale"] = bool(age >= _STALE_DAYS and not view.get("pinned")
                            and int(view.get("importance") or 0) <= 3)
    return view


def _user_entries(db: Session, user: User) -> list[MemoryEntry]:
    return db.scalars(
        select(MemoryEntry).where(MemoryEntry.user_id == user.id)
        .order_by(MemoryEntry.updated_at.desc()).limit(_SCAN_LIMIT)).all()


def _filter_views(views: list[dict], *, pinned: bool | None,
                  min_importance: int, language: str,
                  updated_after: datetime | None,
                  updated_before: datetime | None) -> list[dict]:
    if updated_after and updated_before and updated_after > updated_before:
        raise HTTPException(
            status_code=422,
            detail="updated_after must not be after updated_before.")
    after, before = _aware(updated_after), _aware(updated_before)
    kept = []
    for view in views:
        if pinned is not None and bool(view.get("pinned")) != pinned:
            continue
        if int(view.get("importance") or 0) < min_importance:
            continue
        if language and view.get("language") != language:
            continue
        updated = _parse_iso(view.get("updated_at"))
        if after and (updated is None or updated < after):
            continue
        if before and (updated is None or updated > before):
            continue
        kept.append(view)
    return kept


def _sort_views(views: list[dict], sort: str) -> list[dict]:
    if sort == "updated":
        return sorted(views, key=lambda v: v.get("updated_at") or "",
                      reverse=True)
    if sort == "created":
        return sorted(views, key=lambda v: v.get("created_at") or "",
                      reverse=True)
    if sort == "importance":
        return sorted(views, key=lambda v: (
            -int(v.get("importance") or 0), not v.get("pinned"),
            v.get("title") or ""))
    if sort == "title":
        return sorted(views, key=lambda v: (v.get("title") or "").casefold())
    # relevance: ranked score when present, else the historical list
    # order (pinned, importance, recency).
    if any("score" in view for view in views):
        return sorted(views, key=lambda v: -float(v.get("score") or 0))
    return sorted(views, key=lambda v: (
        not v.get("pinned"), -int(v.get("importance") or 0),
        _neg_iso(v.get("updated_at"))))


def _neg_iso(value: str | None) -> float:
    parsed = _parse_iso(value)
    return -parsed.timestamp() if parsed else 0.0


def _snippet(view: dict, query: str) -> dict:
    """Where the query matched + a redacted content snippet."""
    terms = memory_service.tokenize(query)
    normalized = memory_service.normalize_text(query).strip()
    matched_in = []
    for field in ("title", "content"):
        text = memory_service.normalize_text(str(view.get(field) or ""))
        if (normalized and normalized in text) or \
                any(term in text for term in terms):
            matched_in.append(field)
    tag_text = " ".join(memory_service.normalize_text(tag)
                        for tag in view.get("tags") or [])
    if terms and any(term in tag_text for term in terms):
        matched_in.append("tags")
    content = " ".join(redact_sensitive(
        str(view.get("content") or "")).split())
    lowered = content.casefold()
    positions = [lowered.find(term) for term in terms]
    positions = [pos for pos in positions if pos >= 0]
    if positions and len(content) > 200:
        start = max(0, min(positions) - 60)
        snippet = ("…" if start else "") + content[start:start + 200] + \
            ("…" if start + 200 < len(content) else "")
    else:
        snippet = content[:200] + ("…" if len(content) > 200 else "")
    view["matched_in"] = matched_in
    view["snippet"] = snippet
    return view


def _page(views: list[dict], limit: int, offset: int) -> list[dict]:
    return views[offset:offset + limit]


@router.post("/memory", status_code=201)
def create(payload: MemoryCreate, user: User = Depends(current_user),
           db: Session = Depends(get_db)):
    try:
        entry = memory_service.create_memory(
            db, user.id, payload.title, payload.content,
            tags=payload.tags, importance=payload.importance,
            pinned=payload.pinned)
    except MemoryError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _audit(db, user, "memory.created", entry.id)
    view = _enrich(memory_service.public(entry))
    view["possible_duplicates"] = memory_service.duplicate_candidates(
        db, user.id, entry.title, entry.content, exclude_id=entry.id)
    return view


@router.post("/memory/bulk")
def create_bulk(payload: MemoryBulkCreate,
                user: User = Depends(current_user),
                db: Session = Depends(get_db)):
    """Create up to 20 memories; per-item outcomes, partial success.

    With ``skip_duplicates`` an item whose similarity to an existing
    memory reaches ``duplicate_threshold`` is skipped (and reported)
    instead of stored.  Invalid items are reported, not fatal."""
    created, skipped, errors = [], [], []
    for index, item in enumerate(payload.items):
        if payload.skip_duplicates:
            duplicates = memory_service.duplicate_candidates(
                db, user.id, item.title, item.content,
                threshold=payload.duplicate_threshold)
            if duplicates:
                skipped.append({"index": index, "title": item.title,
                                "reason": "duplicate",
                                "duplicates": duplicates})
                continue
        try:
            entry = memory_service.create_memory(
                db, user.id, item.title, item.content, tags=item.tags,
                importance=item.importance, pinned=item.pinned)
        except MemoryError as exc:
            errors.append({"index": index, "title": item.title,
                           "error": str(exc)})
            continue
        _audit(db, user, "memory.created", entry.id)
        created.append(_enrich(memory_service.public(entry)))
    body = {"created": created, "created_count": len(created),
            "skipped": skipped, "skipped_count": len(skipped),
            "errors": errors, "error_count": len(errors)}
    return JSONResponse(status_code=201 if created else 200, content=body)


@router.get("/memory")
def list_entries(
    q: str = Query(default="", max_length=500),
    tag: str = Query(default="", max_length=40),
    category: str = Query(default="", max_length=40),
    pinned: bool | None = Query(default=None),
    min_importance: int = Query(default=1, ge=1, le=5),
    language: Literal["", "ar", "en", "mixed", "unknown"] = "",
    updated_after: datetime | None = Query(default=None),
    updated_before: datetime | None = Query(default=None),
    sort: Literal["relevance", "updated", "created", "importance",
                  "title"] = "relevance",
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=10_000),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """List/filter memories.  ``q``/``tag``/``category`` use the ranked
    normalized search (top-200 window); other filters apply on top."""
    if q.strip() or tag.strip() or category.strip():
        views = memory_service.search_memories(
            db, user.id, query=q, limit=_RANKED_WINDOW,
            category=category, tag=tag)
    else:
        views = [memory_service.public(entry)
                 for entry in _user_entries(db, user)]
    views = _filter_views(views, pinned=pinned,
                          min_importance=min_importance, language=language,
                          updated_after=updated_after,
                          updated_before=updated_before)
    views = _sort_views(views, sort)
    page = [_enrich(view) for view in _page(views, limit, offset)]
    if q.strip():
        page = [_snippet(view, q) for view in page]
    return {"memories": page, "count": len(page), "total": len(views),
            "limit": limit, "offset": offset,
            "filters": {"q": q, "tag": tag, "category": category,
                        "pinned": pinned, "min_importance": min_importance,
                        "language": language or None, "sort": sort}}


@router.get("/memory/search")
def search(
    q: str = Query(default="", max_length=500),
    category: str = Query(default="", max_length=40),
    tag: str = Query(default="", max_length=40),
    pinned: bool | None = Query(default=None),
    min_importance: int = Query(default=1, ge=1, le=5),
    language: Literal["", "ar", "en", "mixed", "unknown"] = "",
    min_score: float = Query(default=0, ge=0, le=1000),
    sort: Literal["relevance", "updated", "created", "importance",
                  "title"] = "relevance",
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=10_000),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Ranked search with Arabic normalization (ة/ه, ي/ى, diacritics...),
    plus route-level filters, snippets and pagination."""
    results = memory_service.search_memories(
        db, user.id, query=q, limit=_RANKED_WINDOW,
        category=category, tag=tag)
    results = [view for view in results
               if float(view.get("score") or 0) >= min_score]
    results = _filter_views(results, pinned=pinned,
                            min_importance=min_importance,
                            language=language, updated_after=None,
                            updated_before=None)
    results = _sort_views(results, sort)
    page = [_snippet(_enrich(view), q) for view in _page(results, limit, offset)]
    return {
        "query": q,
        "normalized_query": memory_service.normalize_text(q).strip(),
        "terms": memory_service.tokenize(q),
        "count": len(page),
        "total": len(results),
        "limit": limit,
        "offset": offset,
        "filters": {"category": category, "tag": tag, "pinned": pinned,
                    "min_importance": min_importance,
                    "language": language or None,
                    "min_score": min_score, "sort": sort},
        "memories": page,
        "results": page,
    }


@router.get("/memory/tags")
def tags(limit: int = Query(default=100, ge=1, le=500),
         user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Tag cloud over the user's memories (normalized grouping)."""
    grouped: dict[str, dict] = {}
    for entry in _user_entries(db, user):
        for raw in entry.tags or []:
            key = memory_service.normalize_text(str(raw)).strip()
            if not key:
                continue
            bucket = grouped.setdefault(key, {
                "tag": key, "count": 0, "pinned_count": 0,
                "max_importance": 0, "last_updated_at": None,
                "_display": Counter()})
            bucket["count"] += 1
            bucket["pinned_count"] += 1 if entry.pinned else 0
            bucket["max_importance"] = max(
                bucket["max_importance"], int(entry.importance or 0))
            updated = entry.updated_at.isoformat() if entry.updated_at else None
            if updated and (bucket["last_updated_at"] is None
                            or updated > bucket["last_updated_at"]):
                bucket["last_updated_at"] = updated
            bucket["_display"][str(raw)] += 1
    rows = []
    for bucket in grouped.values():
        bucket["display_tag"] = bucket.pop("_display").most_common(1)[0][0]
        rows.append(bucket)
    rows.sort(key=lambda row: (-row["count"], row["tag"]))
    return {"count": min(len(rows), limit), "total": len(rows),
            "tags": rows[:limit]}


@router.get("/memory/categories")
def categories(user: User = Depends(current_user),
               db: Session = Depends(get_db)):
    """Per-category totals with pinned/importance/language breakdown."""
    grouped: dict[str, dict] = {}
    for entry in _user_entries(db, user):
        view = memory_service.public(entry)
        bucket = grouped.setdefault(view["category"], {
            "category": view["category"],
            "category_ar": view["category_ar"], "count": 0,
            "pinned_count": 0, "_importance": 0, "languages": Counter()})
        bucket["count"] += 1
        bucket["pinned_count"] += 1 if entry.pinned else 0
        bucket["_importance"] += int(entry.importance or 0)
        bucket["languages"][view["language"]] += 1
    rows = []
    for bucket in grouped.values():
        bucket["average_importance"] = round(
            bucket.pop("_importance") / bucket["count"], 2)
        bucket["languages"] = dict(bucket["languages"])
        rows.append(bucket)
    rows.sort(key=lambda row: (-row["count"], row["category"]))
    return {"count": len(rows), "categories": rows}


@router.get("/memory/context")
def context_preview(
    q: str = Query(default="", max_length=500),
    limit: int = Query(default=8, ge=1, le=20),
    max_chars: int = Query(default=6000, ge=200, le=12_000),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """The memory block a chat call would inject for ``q`` (no AI call),
    capped at a line boundary with a token estimate."""
    block = memory_service.context_block(db, user.id, query=q, limit=limit)
    entries = memory_service.relevant_memories(
        db, user.id, query=q, limit=limit) if block else []
    truncated = len(block) > max_chars
    if truncated:
        block = block[:max_chars].rsplit("\n", 1)[0] + \
            "\n[... memory truncated ...]"
    views = []
    for entry in entries:
        view = memory_service.public(entry)
        views.append({"id": view["id"], "title": view["title"],
                      "category": view["category"],
                      "category_ar": view["category_ar"],
                      "importance": view["importance"],
                      "pinned": view["pinned"],
                      "preview": " ".join(redact_sensitive(
                          view["content"]).split())[:200]})
    return {"query": q, "context": block, "chars": len(block),
            "estimated_tokens": estimate_tokens(block),
            "truncated": truncated, "count": len(views),
            "memories": views}


@router.get("/memory/summary")
def summary(
    stale_days: int = Query(default=90, ge=1, le=3650),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Context summary: categories, top tags, duplicates, stale items."""
    return memory_service.memory_summary(db, user.id, stale_days=stale_days)


@router.get("/memory/graph")
def graph(
    limit: int = Query(default=50, ge=1, le=200),
    min_score: float = Query(default=2.0, ge=0, le=100),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Relation graph (nodes + edges) over the user's memories."""
    return memory_service.memory_graph(db, user.id, limit=limit,
                                       min_score=min_score)


@router.get("/memory/duplicates")
def duplicates(
    threshold: float = Query(default=0.55, ge=0, le=1),
    limit: int = Query(default=50, ge=1, le=200),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    pairs = memory_service.find_duplicates(
        db, user.id, threshold=threshold, limit=limit)
    return {"count": len(pairs), "threshold": threshold, "pairs": pairs}


@router.get("/memory/stale")
def stale(
    days: int = Query(default=90, ge=1, le=3650),
    limit: int = Query(default=50, ge=1, le=200),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    rows = memory_service.stale_memories(db, user.id, days=days, limit=limit)
    return {"count": len(rows), "days": days, "memories": rows}


@router.get("/memory/{entry_id}/related")
def related(
    entry_id: str,
    limit: int = Query(default=6, ge=1, le=50),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    entry = _own(db, user, entry_id)
    rows = memory_service.related_memories(db, user.id, entry, limit=limit)
    return {
        "memory_id": entry.id,
        "count": len(rows),
        "related": rows,
        "memories": rows,
    }


@router.post("/memory/{entry_id}/pin")
def pin(entry_id: str, payload: MemoryPinRequest,
        user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Pin/unpin without a full PATCH (pinned memories rank first and
    are exempt from staleness)."""
    entry = _own(db, user, entry_id)
    entry = memory_service.update_memory(db, entry, pinned=payload.pinned)
    _audit(db, user, "memory.pinned" if payload.pinned else "memory.unpinned",
           entry.id)
    return _enrich(memory_service.public(entry))


@router.post("/memory/{entry_id}/review")
def review(entry_id: str, user: User = Depends(current_user),
           db: Session = Depends(get_db)):
    """Mark a memory as reviewed now, clearing it from the stale list
    without changing its content."""
    entry = _own(db, user, entry_id)
    entry = memory_service.update_memory(db, entry)
    _audit(db, user, "memory.reviewed", entry.id)
    view = _enrich(memory_service.public(entry))
    view["reviewed_at"] = view["updated_at"]
    return view


@router.get("/memory/{entry_id}")
def get_entry(entry_id: str, user: User = Depends(current_user),
              db: Session = Depends(get_db)):
    return _enrich(memory_service.public(_own(db, user, entry_id)))


@router.patch("/memory/{entry_id}")
def update(entry_id: str, payload: MemoryUpdate,
           user: User = Depends(current_user), db: Session = Depends(get_db)):
    entry = _own(db, user, entry_id)
    fields = payload.model_dump()
    try:
        entry = memory_service.update_memory(db, entry, **fields)
    except MemoryError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if any(value is not None for value in fields.values()):
        _audit(db, user, "memory.updated", entry.id)
    return _enrich(memory_service.public(entry))


@router.delete("/memory/{entry_id}", status_code=204)
def delete(entry_id: str, user: User = Depends(current_user),
           db: Session = Depends(get_db)):
    entry = _own(db, user, entry_id)
    memory_service.delete_memory(db, entry)
    _audit(db, user, "memory.deleted", entry_id)
    return None
