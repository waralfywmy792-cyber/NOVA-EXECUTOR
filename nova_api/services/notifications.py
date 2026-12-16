"""In-app notifications: created by the system, read and cleared by the owner."""
from datetime import datetime, timezone

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from nova_api.models import Notification, User

KINDS = {"info", "approval", "task", "security", "system"}


def notify(db: Session, user_id: str, title: str, body: str = "",
           kind: str = "info") -> Notification:
    """Queue a notification for one user. Caller commits."""
    note = Notification(
        user_id=user_id,
        kind=kind if kind in KINDS else "info",
        title=title[:160],
        body=body[:2000],
    )
    db.add(note)
    return note


def public(note: Notification) -> dict:
    return {
        "id": note.id,
        "kind": note.kind,
        "title": note.title,
        "body": note.body,
        "is_read": note.read_at is not None,
        "created_at": note.created_at.isoformat(),
        "read_at": note.read_at.isoformat() if note.read_at else None,
    }


def list_notifications(db: Session, user: User, unread_only: bool = False,
                       limit: int = 50, offset: int = 0,
                       kind: str | None = None, query_text: str | None = None) -> dict:
    query = select(Notification).where(Notification.user_id == user.id)
    if unread_only:
        query = query.where(Notification.read_at.is_(None))
    if kind:
        query = query.where(Notification.kind == (kind if kind in KINDS else "info"))
    if query_text:
        needle = f"%{query_text.strip()[:120]}%"
        query = query.where(or_(Notification.title.ilike(needle),
                                Notification.body.ilike(needle)))
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = db.scalars(
        query.order_by(Notification.created_at.desc())
        .offset(max(0, offset)).limit(max(1, min(limit, 200)))
    ).all()
    unread = db.scalar(
        select(func.count()).select_from(Notification).where(
            Notification.user_id == user.id, Notification.read_at.is_(None)
        )
    ) or 0
    return {"notifications": [public(row) for row in rows],
            "unread_count": unread, "total": total,
            "limit": max(1, min(limit, 200)), "offset": max(0, offset)}


def mark_read(db: Session, user: User, note_id: str) -> Notification | None:
    note = db.scalar(select(Notification).where(
        Notification.id == note_id, Notification.user_id == user.id
    ))
    if note is None:
        return None
    if note.read_at is None:
        note.read_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(note)
    return note


def mark_all_read(db: Session, user: User) -> int:
    rows = db.scalars(select(Notification).where(
        Notification.user_id == user.id, Notification.read_at.is_(None)
    )).all()
    now = datetime.now(timezone.utc)
    for row in rows:
        row.read_at = now
    db.commit()
    return len(rows)


def delete_notification(db: Session, user: User, note_id: str) -> bool:
    note = db.scalar(select(Notification).where(
        Notification.id == note_id, Notification.user_id == user.id
    ))
    if note is None:
        return False
    db.delete(note)
    db.commit()
    return True


def notification_stats(db: Session, user: User) -> dict:
    """Counts by kind and read state for the signed-in user only."""
    by_kind = dict(db.execute(
        select(Notification.kind, func.count())
        .where(Notification.user_id == user.id)
        .group_by(Notification.kind)
    ).all())
    total = sum(by_kind.values())
    unread = db.scalar(
        select(func.count()).select_from(Notification).where(
            Notification.user_id == user.id,
            Notification.read_at.is_(None),
        )
    ) or 0
    return {
        "total": total,
        "unread": unread,
        "read": total - unread,
        "by_kind": {kind: by_kind.get(kind, 0) for kind in sorted(KINDS)},
    }


def mark_kind_read(db: Session, user: User, kind: str) -> int:
    """Mark every unread notification of one kind as read."""
    if kind not in KINDS:
        return 0
    rows = db.scalars(select(Notification).where(
        Notification.user_id == user.id,
        Notification.kind == kind,
        Notification.read_at.is_(None),
    )).all()
    now = datetime.now(timezone.utc)
    for row in rows:
        row.read_at = now
    db.commit()
    return len(rows)


def delete_read_notifications(db: Session, user: User) -> int:
    """Delete only notifications the owner has already read."""
    rows = db.scalars(select(Notification).where(
        Notification.user_id == user.id,
        Notification.read_at.is_not(None),
    )).all()
    for row in rows:
        db.delete(row)
    db.commit()
    return len(rows)
