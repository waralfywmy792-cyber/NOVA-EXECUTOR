"""Export and import a user's own workspace data as JSON.

Exports never include passwords, tokens, or vault secret values. Import is
bounded and only restores memories and preferences, skipping duplicates.
"""
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from nova_api.models import (Conversation, MemoryEntry, Notification, Task,
                             User)
from nova_api.services import preferences as prefs

EXPORT_VERSION = 1
MAX_IMPORT_MEMORIES = 200


def export_workspace(db: Session, user: User) -> dict:
    memories = db.scalars(select(MemoryEntry).where(
        MemoryEntry.user_id == user.id
    ).order_by(MemoryEntry.created_at)).all()
    tasks = db.scalars(select(Task).where(
        Task.user_id == user.id
    ).order_by(Task.created_at.desc()).limit(200)).all()
    conversations = db.scalars(select(Conversation).where(
        Conversation.user_id == user.id
    ).order_by(Conversation.updated_at.desc()).limit(100)).all()
    notes = db.scalars(select(Notification).where(
        Notification.user_id == user.id
    ).order_by(Notification.created_at.desc()).limit(200)).all()
    return {
        "export_version": EXPORT_VERSION,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "account": {"email": user.email,
                    "email_verified": bool(user.email_verified)},
        "preferences": prefs.get_preferences(db, user),
        "memories": [{
            "title": m.title, "content": m.content, "tags": m.tags or [],
            "importance": m.importance, "pinned": bool(m.pinned),
        } for m in memories],
        "tasks": [{
            "instruction": t.instruction, "status": t.status,
            "priority": t.priority, "progress": t.progress,
        } for t in tasks],
        "conversations": [{
            "title": c.title,
            "messages": [{"role": msg.role, "content": msg.content}
                         for msg in c.messages],
        } for c in conversations],
        "notifications": [{
            "kind": n.kind, "title": n.title, "body": n.body,
            "is_read": n.read_at is not None,
        } for n in notes],
    }


class ImportError_(ValueError):
    pass


def import_workspace(db: Session, user: User, payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise ImportError_("import payload must be a JSON object")
    if payload.get("export_version") not in (None, EXPORT_VERSION):
        raise ImportError_("unsupported export_version")
    memories = payload.get("memories") or []
    if not isinstance(memories, list) or len(memories) > MAX_IMPORT_MEMORIES:
        raise ImportError_(f"memories must be a list of at most {MAX_IMPORT_MEMORIES}")
    existing = {
        (m.title.strip().lower(), m.content.strip())
        for m in db.scalars(select(MemoryEntry).where(
            MemoryEntry.user_id == user.id)).all()
    }
    added = skipped = 0
    for item in memories:
        if not isinstance(item, dict):
            skipped += 1
            continue
        title = str(item.get("title") or "").strip()[:160]
        content = str(item.get("content") or "").strip()[:8000]
        if not title or not content:
            skipped += 1
            continue
        key = (title.lower(), content)
        if key in existing:
            skipped += 1
            continue
        tags = item.get("tags") or []
        db.add(MemoryEntry(
            user_id=user.id, title=title, content=content,
            tags=[str(tag)[:40] for tag in tags[:10]] if isinstance(tags, list) else [],
            importance=max(1, min(5, int(item.get("importance") or 3))),
            pinned=bool(item.get("pinned")),
        ))
        existing.add(key)
        added += 1
    preferences_applied = False
    if isinstance(payload.get("preferences"), dict) and payload["preferences"]:
        try:
            prefs.update_preferences(db, user, payload["preferences"])
            preferences_applied = True
        except prefs.PreferenceError as exc:
            db.rollback()
            raise ImportError_(f"invalid preferences: {exc}") from exc
    db.commit()
    return {"memories_added": added, "memories_skipped": skipped,
            "preferences_applied": preferences_applied}
