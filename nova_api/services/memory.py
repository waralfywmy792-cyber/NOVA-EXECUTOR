"""Long-term memory: per-user notes with tags, importance and text search."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from nova_api.models import MemoryEntry

MAX_TITLE = 160
MAX_CONTENT = 8000
MAX_TAGS = 12


class MemoryError(ValueError):
    pass


def _clean_tags(tags) -> list[str]:
    cleaned = []
    for tag in tags or []:
        value = str(tag).strip().lower()[:40]
        if value and value not in cleaned:
            cleaned.append(value)
    if len(cleaned) > MAX_TAGS:
        raise MemoryError(f"at most {MAX_TAGS} tags")
    return cleaned


def public(entry: MemoryEntry) -> dict:
    return {
        "id": entry.id,
        "title": entry.title,
        "content": entry.content,
        "tags": entry.tags or [],
        "importance": entry.importance,
        "pinned": bool(entry.pinned),
        "created_at": entry.created_at.isoformat(),
        "updated_at": entry.updated_at.isoformat(),
    }


def create_memory(db: Session, user_id: str, title: str, content: str,
                  tags=None, importance: int = 3, pinned: bool = False) -> MemoryEntry:
    title = (title or "").strip()
    content = (content or "").strip()
    if not title or len(title) > MAX_TITLE:
        raise MemoryError("title is required (max 160 characters)")
    if not content or len(content) > MAX_CONTENT:
        raise MemoryError("content is required (max 8000 characters)")
    if not 1 <= int(importance) <= 5:
        raise MemoryError("importance must be between 1 and 5")
    entry = MemoryEntry(
        user_id=user_id, title=title, content=content,
        tags=_clean_tags(tags), importance=int(importance), pinned=bool(pinned),
    )
    db.add(entry)
    db.commit()
    db.refresh(entry)
    return entry


def list_memories(db: Session, user_id: str, query: str = "",
                  tag: str = "", limit: int = 50) -> list[MemoryEntry]:
    stmt = select(MemoryEntry).where(MemoryEntry.user_id == user_id)
    if query:
        like = f"%{query.strip()}%"
        stmt = stmt.where(or_(
            MemoryEntry.title.ilike(like),
            MemoryEntry.content.ilike(like),
        ))
    rows = db.scalars(
        stmt.order_by(
            MemoryEntry.pinned.desc(),
            MemoryEntry.importance.desc(),
            MemoryEntry.updated_at.desc(),
        ).limit(max(1, min(limit, 200)))
    ).all()
    if tag:
        wanted = tag.strip().lower()
        rows = [row for row in rows if wanted in (row.tags or [])]
    return rows


def get_memory(db: Session, user_id: str, entry_id: str) -> MemoryEntry | None:
    return db.scalar(select(MemoryEntry).where(
        MemoryEntry.id == entry_id, MemoryEntry.user_id == user_id
    ))


def update_memory(db: Session, entry: MemoryEntry, **fields) -> MemoryEntry:
    if "title" in fields and fields["title"] is not None:
        title = str(fields["title"]).strip()
        if not title or len(title) > MAX_TITLE:
            raise MemoryError("title is required (max 160 characters)")
        entry.title = title
    if "content" in fields and fields["content"] is not None:
        content = str(fields["content"]).strip()
        if not content or len(content) > MAX_CONTENT:
            raise MemoryError("content is required (max 8000 characters)")
        entry.content = content
    if "tags" in fields and fields["tags"] is not None:
        entry.tags = _clean_tags(fields["tags"])
    if "importance" in fields and fields["importance"] is not None:
        if not 1 <= int(fields["importance"]) <= 5:
            raise MemoryError("importance must be between 1 and 5")
        entry.importance = int(fields["importance"])
    if "pinned" in fields and fields["pinned"] is not None:
        entry.pinned = bool(fields["pinned"])
    entry.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(entry)
    return entry


def delete_memory(db: Session, entry: MemoryEntry) -> None:
    db.delete(entry)
    db.commit()


def context_block(db: Session, user_id: str, query: str = "", limit: int = 8) -> str:
    """Compact memory summary for injecting into an AI prompt."""
    rows = list_memories(db, user_id, query=query, limit=limit)
    if not rows:
        return ""
    lines = [f"- {row.title}: {row.content[:300]}" for row in rows]
    return "Long-term memory:\n" + "\n".join(lines)
