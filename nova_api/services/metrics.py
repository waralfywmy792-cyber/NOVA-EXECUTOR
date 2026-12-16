"""Lightweight runtime metrics: request counts and per-user totals.

Counters live in process memory and reset on restart; database totals are
read live. Nothing here exposes another user's data or any secret.
"""
import threading
import time
from collections import Counter

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from nova_api.models import (AgentAssignment, Approval, AuditEvent,
                             Conversation, MemoryEntry, Notification, Task,
                             User)

_STARTED = time.monotonic()
_LOCK = threading.Lock()
_REQUESTS: Counter = Counter()
_ERRORS: Counter = Counter()


def record_request(method: str, status_code: int) -> None:
    with _LOCK:
        _REQUESTS[method] += 1
        if status_code >= 400:
            _ERRORS[status_code] += 1


def runtime_snapshot() -> dict:
    with _LOCK:
        requests = dict(_REQUESTS)
        errors = {str(code): count for code, count in _ERRORS.items()}
    return {
        "uptime_seconds": round(time.monotonic() - _STARTED, 1),
        "requests_by_method": requests,
        "total_requests": sum(requests.values()),
        "errors_by_status": errors,
    }


def _count(db: Session, model, user: User) -> int:
    return db.scalar(
        select(func.count()).select_from(model).where(model.user_id == user.id)
    ) or 0


def user_totals(db: Session, user: User) -> dict:
    tasks_by_status = dict(db.execute(
        select(Task.status, func.count()).where(Task.user_id == user.id)
        .group_by(Task.status)
    ).all())
    return {
        "tasks": _count(db, Task, user),
        "tasks_by_status": tasks_by_status,
        "conversations": _count(db, Conversation, user),
        "memories": _count(db, MemoryEntry, user),
        "dispatches": _count(db, AgentAssignment, user),
        "pending_approvals": db.scalar(
            select(func.count()).select_from(Approval).where(
                Approval.user_id == user.id, Approval.decision == "pending"
            )
        ) or 0,
        "unread_notifications": db.scalar(
            select(func.count()).select_from(Notification).where(
                Notification.user_id == user.id,
                Notification.read_at.is_(None),
            )
        ) or 0,
        "audit_events": _count(db, AuditEvent, user),
    }
