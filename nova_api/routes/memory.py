"""Long-term memory endpoints: CRUD, ranked search, summary, relations.

Route order matters: the literal ``/memory/search`` / ``/memory/summary``
(and graph/duplicates/stale) routes are registered before
``/memory/{entry_id}`` so they are never swallowed as an entry id.
Every endpoint is scoped to the authenticated user.
"""
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from nova_api.db import get_db
from nova_api.models import AuditEvent, User
from nova_api.services import memory as memory_service
from nova_api.services.dependencies import current_user
from nova_api.services.memory import MemoryError

router = APIRouter()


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


def _audit(db: Session, user: User, event: str, entry_id: str) -> None:
    db.add(AuditEvent(user_id=user.id, event_type=event,
                      details={"memory_id": entry_id}))
    db.commit()


def _own(db: Session, user: User, entry_id: str):
    entry = memory_service.get_memory(db, user.id, entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="Memory not found.")
    return entry


@router.post("/memory", status_code=201)
def create(payload: MemoryCreate, user: User = Depends(current_user),
           db: Session = Depends(get_db)):
    try:
        entry = memory_service.create_memory(
            db, user.id, payload.title, payload.content,
            tags=payload.tags, importance=payload.importance,
            pinned=payload.pinned,
        )
    except MemoryError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _audit(db, user, "memory.created", entry.id)
    view = memory_service.public(entry)
    view["possible_duplicates"] = memory_service.duplicate_candidates(
        db, user.id, entry.title, entry.content, exclude_id=entry.id)
    return view


@router.get("/memory")
def list_entries(
    q: str = Query(default=""),
    tag: str = Query(default=""),
    limit: int = Query(default=50, ge=1, le=200),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    rows = memory_service.list_memories(db, user.id, query=q, tag=tag,
                                        limit=limit)
    return {"memories": [memory_service.public(row) for row in rows]}


@router.get("/memory/search")
def search(
    q: str = Query(default=""),
    category: str = Query(default=""),
    tag: str = Query(default=""),
    limit: int = Query(default=50, ge=1, le=200),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Ranked search with Arabic normalization (ة/ه, ي/ى, diacritics...)."""
    results = memory_service.search_memories(
        db, user.id, query=q, limit=limit, category=category, tag=tag)
    return {
        "query": q,
        "normalized_query": memory_service.normalize_text(q).strip(),
        "terms": memory_service.tokenize(q),
        "count": len(results),
        "memories": results,
        "results": results,
    }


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


@router.get("/memory/{entry_id}")
def get_entry(entry_id: str, user: User = Depends(current_user),
              db: Session = Depends(get_db)):
    return memory_service.public(_own(db, user, entry_id))


@router.patch("/memory/{entry_id}")
def update(entry_id: str, payload: MemoryUpdate,
           user: User = Depends(current_user), db: Session = Depends(get_db)):
    entry = _own(db, user, entry_id)
    try:
        entry = memory_service.update_memory(db, entry, **payload.model_dump())
    except MemoryError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _audit(db, user, "memory.updated", entry.id)
    return memory_service.public(entry)


@router.delete("/memory/{entry_id}", status_code=204)
def delete(entry_id: str, user: User = Depends(current_user),
           db: Session = Depends(get_db)):
    entry = _own(db, user, entry_id)
    memory_service.delete_memory(db, entry)
    _audit(db, user, "memory.deleted", entry_id)
    return None
