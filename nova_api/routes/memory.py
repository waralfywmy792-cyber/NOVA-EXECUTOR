"""Long-term memory endpoints: CRUD and text search, isolated per user."""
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
    db.add(AuditEvent(user_id=user.id, event_type=event, details={"memory_id": entry_id}))
    db.commit()


@router.post("/memory", status_code=201)
def create(payload: MemoryCreate, user: User = Depends(current_user),
           db: Session = Depends(get_db)):
    try:
        entry = memory_service.create_memory(
            db, user.id, payload.title, payload.content,
            tags=payload.tags, importance=payload.importance, pinned=payload.pinned,
        )
    except MemoryError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _audit(db, user, "memory.created", entry.id)
    return memory_service.public(entry)


@router.get("/memory")
def list_entries(
    q: str = Query(default=""),
    tag: str = Query(default=""),
    limit: int = Query(default=50, ge=1, le=200),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    rows = memory_service.list_memories(db, user.id, query=q, tag=tag, limit=limit)
    return {"memories": [memory_service.public(row) for row in rows]}


@router.get("/memory/{entry_id}")
def get_entry(entry_id: str, user: User = Depends(current_user),
              db: Session = Depends(get_db)):
    entry = memory_service.get_memory(db, user.id, entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="Memory not found.")
    return memory_service.public(entry)


@router.patch("/memory/{entry_id}")
def update(entry_id: str, payload: MemoryUpdate,
           user: User = Depends(current_user), db: Session = Depends(get_db)):
    entry = memory_service.get_memory(db, user.id, entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="Memory not found.")
    try:
        entry = memory_service.update_memory(db, entry, **payload.model_dump())
    except MemoryError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _audit(db, user, "memory.updated", entry.id)
    return memory_service.public(entry)


@router.delete("/memory/{entry_id}", status_code=204)
def delete(entry_id: str, user: User = Depends(current_user),
           db: Session = Depends(get_db)):
    entry = memory_service.get_memory(db, user.id, entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="Memory not found.")
    memory_service.delete_memory(db, entry)
    _audit(db, user, "memory.deleted", entry_id)
    return None
