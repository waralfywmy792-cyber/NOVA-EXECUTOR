"""Human approvals for high-impact tasks and high-risk tools.

Approvals expire, carry a reason for the decision, are scoped to their owner,
and every step (requested, decided, expired, executed) hits the audit log.
Approving a task only queues it; approving a tool lets it run exactly once
through POST /approvals/{id}/execute.
"""
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from nova_api.db import get_db
from nova_api.models import Approval, AuditEvent, Task, User
from nova_api.services.approval import (
    approval_seconds_left,
    can_decide,
    can_execute,
    clean_decision_reason,
    decision_guard,
    expiry_state,
    is_expired,
    summarize_approvals,
    tool_args_fingerprint,
)
from nova_api.services.dependencies import current_user
from nova_api.services.policy import redact_sensitive, validate_tool_args_shape
from nova_api.services.tools import ToolError, run_tool

router = APIRouter()


class ApprovalDecision(BaseModel):
    decision: str = Field(pattern=r"^(approved|rejected)$")
    reason: str = Field(default="", max_length=500)


def _sweep_expired(db: Session, user: User) -> int:
    """Expire the user's overdue pending approvals; returns how many."""
    rows = db.scalars(select(Approval).where(
        Approval.decision == "pending",
        or_(Approval.user_id == user.id,
            Approval.task_id.in_(select(Task.id).where(Task.user_id == user.id))),
    )).all()
    changed = 0
    for approval in rows:
        if is_expired(approval):
            approval.decision = "expired"
            approval.decided_at = datetime.now(timezone.utc)
            if approval.task_id:
                task = db.get(Task, approval.task_id)
                if task and task.status == "awaiting_approval":
                    task.status = "rejected"
            db.add(AuditEvent(
                user_id=user.id, task_id=approval.task_id,
                event_type="approval.expired",
                details={"approval_id": approval.id, "kind": approval.kind},
            ))
            changed += 1
    if changed:
        db.commit()
    return changed


def _own(db: Session, user: User, approval_id: str) -> Approval:
    approval = db.scalar(select(Approval).where(Approval.id == approval_id))
    if approval is None:
        raise HTTPException(status_code=404, detail="Approval not found.")
    owner_id = approval.user_id
    if owner_id is None and approval.task_id:
        task = db.get(Task, approval.task_id)
        owner_id = task.user_id if task else None
    if owner_id != user.id:
        raise HTTPException(status_code=404, detail="Approval not found.")
    return approval


def _public(db: Session, approval: Approval) -> dict:
    instruction = None
    if approval.task_id:
        task = db.get(Task, approval.task_id)
        instruction = task.instruction if task else None
    return {
        "id": approval.id,
        "kind": approval.kind,
        "task_id": approval.task_id,
        "instruction": instruction,
        "tool_name": approval.tool_name,
        # Arguments are shown so the human knows what they approve,
        # but credential-shaped values inside them stay masked.
        "tool_args": redact_sensitive(approval.tool_args or {}),
        "tool_args_fingerprint": tool_args_fingerprint(
            approval.tool_name, approval.tool_args or {})
        if approval.kind == "tool" else None,
        "reason": approval.reason,
        "decision": approval.decision,
        "decision_reason": approval.decision_reason,
        "expires_at": approval.expires_at.isoformat() if approval.expires_at else None,
        "executed_at": approval.executed_at.isoformat() if approval.executed_at else None,
        "created_at": approval.created_at.isoformat(),
        "decided_at": approval.decided_at.isoformat() if approval.decided_at else None,
        "expiry_state": expiry_state(approval),
        "expires_in_seconds": approval_seconds_left(approval),
        "can_decide": can_decide(approval),
        "can_execute": bool(approval.kind == "tool"
                            and can_execute(approval)),
    }


def _own_scope(user: User):
    """Approvals belonging to the user directly or via their tasks."""
    return or_(Approval.user_id == user.id,
               Approval.task_id.in_(
                   select(Task.id).where(Task.user_id == user.id)))


_DECISIONS = ("pending", "approved", "rejected", "expired")
_KINDS = ("task", "tool")


@router.get("/approvals")
def list_approvals(
    decision: str | None = Query(default=None),
    kind: str | None = Query(default=None),
    tool_name: str | None = Query(default=None, max_length=80),
    expiring_soon: bool = Query(default=False),
    sort: str = Query(default="newest"),
    limit: int = Query(default=100, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Own approvals, expired ones swept first, optionally filtered.

    Defaults reproduce the original behaviour (newest first, max 100).
    ``sort=expiring`` puts the soonest-expiring pending approvals first.
    """
    if decision is not None and decision not in _DECISIONS:
        raise HTTPException(status_code=400,
                            detail=f"decision must be one of {', '.join(_DECISIONS)}")
    if kind is not None and kind not in _KINDS:
        raise HTTPException(status_code=400,
                            detail=f"kind must be one of {', '.join(_KINDS)}")
    if sort not in {"newest", "oldest", "expiring"}:
        raise HTTPException(status_code=400,
                            detail="sort must be newest, oldest or expiring")
    _sweep_expired(db, user)
    query = select(Approval).where(_own_scope(user))
    if decision is not None:
        query = query.where(Approval.decision == decision)
    if kind is not None:
        query = query.where(Approval.kind == kind)
    if tool_name:
        query = query.where(Approval.tool_name == tool_name)
    ordering = {
        "newest": (Approval.created_at.desc(),),
        "oldest": (Approval.created_at.asc(),),
        "expiring": (Approval.expires_at.asc().nulls_last(),
                     Approval.created_at.asc()),
    }[sort]
    rows = db.scalars(query.order_by(*ordering)
                      .limit(limit).offset(offset)).all()
    if expiring_soon:
        rows = [row for row in rows
                if expiry_state(row) == "expiring_soon"]
    return [_public(db, row) for row in rows]


@router.get("/approvals/summary")
def approvals_summary(user: User = Depends(current_user),
                      db: Session = Depends(get_db)):
    """Counts, approval rate and expiry pressure for the user."""
    expired_now = _sweep_expired(db, user)
    rows = db.scalars(select(Approval).where(_own_scope(user))).all()
    return {**summarize_approvals(rows), "expired_by_sweep": expired_now}


@router.post("/approvals/expire-sweep")
def expire_sweep(user: User = Depends(current_user),
                 db: Session = Depends(get_db)):
    """Explicitly expire overdue pending approvals (also done on read)."""
    expired = _sweep_expired(db, user)
    return {"expired": expired}


class BulkRejectRequest(BaseModel):
    approval_ids: list[UUID] = Field(min_length=1, max_length=50)
    reason: str = Field(default="", max_length=500)


@router.post("/approvals/bulk-reject")
def bulk_reject_approvals(
    payload: BulkRejectRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Reject several pending approvals at once (never bulk-approve).

    Clearing a queue of stale requests is safe to batch; granting
    high-impact actions is not, so only rejection is offered. Items
    that are not the caller's, already decided, or expired are
    skipped and reported, never silently acted on.
    """
    _sweep_expired(db, user)
    reason = clean_decision_reason(payload.reason)
    rejected, skipped = [], []
    seen: set[str] = set()
    for approval_id in payload.approval_ids:
        key = str(approval_id)
        if key in seen:
            skipped.append({"id": key, "reason": "duplicate"})
            continue
        seen.add(key)
        try:
            approval = _own(db, user, key)
        except HTTPException:
            skipped.append({"id": key, "reason": "not_found"})
            continue
        guard = decision_guard(approval, "rejected")
        if not guard["allowed"]:
            skipped.append({"id": key, "reason": approval.decision})
            continue
        approval.decision = "rejected"
        approval.decision_reason = reason
        approval.decided_at = datetime.now(timezone.utc)
        if approval.task_id:
            task = db.get(Task, approval.task_id)
            if task and task.status == "awaiting_approval":
                task.status = "rejected"
        db.add(AuditEvent(
            user_id=user.id, task_id=approval.task_id,
            event_type="approval.rejected",
            details={"approval_id": approval.id, "kind": approval.kind,
                     "tool": approval.tool_name, "reason": reason,
                     "bulk": True}))
        rejected.append(key)
    db.commit()
    return {"rejected": rejected, "skipped": skipped,
            "rejected_count": len(rejected)}


@router.get("/approvals/{approval_id}")
def get_approval(approval_id: UUID, user: User = Depends(current_user),
                 db: Session = Depends(get_db)):
    _sweep_expired(db, user)
    return _public(db, _own(db, user, str(approval_id)))


@router.post("/approvals/{approval_id}")
def decide_approval(
    approval_id: UUID,
    payload: ApprovalDecision,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    _sweep_expired(db, user)
    approval = _own(db, user, str(approval_id))
    guard = decision_guard(approval, payload.decision)
    if not guard["allowed"]:
        raise HTTPException(
            status_code=guard["status_code"], detail=guard["message"])
    approval.decision = payload.decision
    approval.decision_reason = clean_decision_reason(payload.reason)
    approval.decided_at = datetime.now(timezone.utc)
    task_status = None
    if approval.task_id:
        task = db.get(Task, approval.task_id)
        if task:
            task.status = "queued" if payload.decision == "approved" else "rejected"
            task_status = task.status
    db.add(AuditEvent(
        user_id=user.id, task_id=approval.task_id,
        event_type=f"approval.{payload.decision}",
        details={"approval_id": approval.id, "kind": approval.kind,
                 "tool": approval.tool_name, "reason": approval.decision_reason,
                 "tool_args_fingerprint": tool_args_fingerprint(
                     approval.tool_name, approval.tool_args or {})
                 if approval.kind == "tool" else None},
    ))
    db.commit()
    return {
        **_public(db, approval),
        "approval_id": approval.id,
        "task_status": task_status,
        "execution_started": False,
        "message": (
            "Approval recorded. Run the approved tool once via "
            "POST /v1/approvals/{id}/execute."
            if approval.kind == "tool" and payload.decision == "approved"
            else "Approval recorded. No external action was executed."
        ),
    }


@router.post("/approvals/{approval_id}/execute")
def execute_approved_tool(
    approval_id: UUID,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Run an approved high-risk tool exactly once."""
    _sweep_expired(db, user)
    approval = _own(db, user, str(approval_id))
    if approval.kind != "tool" or not approval.tool_name:
        raise HTTPException(status_code=400, detail="Only tool approvals can be executed here.")
    if approval.decision != "approved":
        raise HTTPException(status_code=403, detail="This tool call is not approved.")
    if approval.executed_at is not None:
        raise HTTPException(status_code=409, detail="This approval was already executed.")
    if approval.expires_at is not None and is_expired(
        type("A", (), {"decision": "pending", "expires_at": approval.expires_at})()
    ):
        approval.decision = "expired"
        db.commit()
        raise HTTPException(status_code=410, detail="This approval has expired.")
    try:
        # Stored arguments are re-validated, not trusted as stored.
        args = validate_tool_args_shape(approval.tool_args or {})
        result = run_tool(approval.tool_name, args, approved=True)
    except ToolError as exc:
        db.add(AuditEvent(
            user_id=user.id, event_type="tool.failed",
            details={"tool": approval.tool_name, "approval_id": approval.id,
                     "error": str(exc)},
        ))
        db.commit()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    approval.executed_at = datetime.now(timezone.utc)
    db.add(AuditEvent(
        user_id=user.id, event_type="tool.executed",
        details={"tool": approval.tool_name, "approval_id": approval.id,
                 "permission": result["permission"],
                 "tool_args_fingerprint": tool_args_fingerprint(
                     approval.tool_name, approval.tool_args or {})},
    ))
    db.commit()
    return {"approval_id": approval.id, **result}


def _audit_query(user: User, event_type: str | None, prefix: str | None,
                 task_id: str | None):
    query = select(AuditEvent).where(AuditEvent.user_id == user.id)
    if event_type:
        query = query.where(AuditEvent.event_type == event_type)
    if prefix:
        # Escape LIKE wildcards: a prefix is a literal prefix, so "%"
        # or "_" from a caller must not widen the filter.
        escaped = prefix.replace("\\", "\\\\").replace("%", "\\%") \
            .replace("_", "\\_")
        query = query.where(
            AuditEvent.event_type.like(f"{escaped}%", escape="\\"))
    if task_id:
        query = query.where(AuditEvent.task_id == task_id)
    return query


@router.get("/audit")
def list_audit(
    event_type: str | None = Query(default=None, max_length=80),
    prefix: str | None = Query(default=None, max_length=80),
    task_id: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Own audit events, newest first; filter by type/prefix/task."""
    rows = db.scalars(
        _audit_query(user, event_type, prefix, task_id)
        .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
        .limit(limit).offset(offset)).all()
    return [{
        "id": row.id,
        "event_type": row.event_type,
        "task_id": row.task_id,
        # Details are masked on the way out too: an older row written
        # before redaction existed must not leak through this endpoint.
        "details": redact_sensitive(row.details or {}),
        "created_at": row.created_at.isoformat(),
    } for row in rows]


@router.get("/audit/summary")
def audit_summary(user: User = Depends(current_user),
                  db: Session = Depends(get_db)):
    """Event counts by type and prefix, plus the covered time span."""
    rows = db.execute(
        select(AuditEvent.event_type, func.count(),
               func.min(AuditEvent.created_at),
               func.max(AuditEvent.created_at))
        .where(AuditEvent.user_id == user.id)
        .group_by(AuditEvent.event_type)).all()
    by_type = {event: count for event, count, _first, _last in rows}
    by_prefix: dict[str, int] = {}
    for event, count in by_type.items():
        head = event.split(".", 1)[0]
        by_prefix[head] = by_prefix.get(head, 0) + count
    firsts = [row[2] for row in rows if row[2] is not None]
    lasts = [row[3] for row in rows if row[3] is not None]
    tasks_touched = db.scalar(
        select(func.count(func.distinct(AuditEvent.task_id)))
        .where(AuditEvent.user_id == user.id,
               AuditEvent.task_id.is_not(None))) or 0
    day_ago = datetime.now(timezone.utc) - timedelta(hours=24)
    recent_rows = db.execute(
        select(AuditEvent.event_type, func.count())
        .where(AuditEvent.user_id == user.id,
               AuditEvent.created_at >= day_ago)
        .group_by(AuditEvent.event_type)).all()
    recent_24h = {event: count for event, count in recent_rows}
    security_events = {
        event: count for event, count in by_type.items()
        if event.startswith(("account.", "approval.", "vault."))
    }
    return {
        "total": sum(by_type.values()),
        "by_event_type": dict(sorted(by_type.items(),
                                     key=lambda item: -item[1])),
        "by_prefix": by_prefix,
        "tasks_touched": tasks_touched,
        "first_event_at": min(firsts).isoformat() if firsts else None,
        "last_event_at": max(lasts).isoformat() if lasts else None,
        "recent_24h": recent_24h,
        "recent_24h_total": sum(recent_24h.values()),
        "security_events": security_events,
        "failed_logins_24h": recent_24h.get("account.login_failed", 0),
    }


# ---------------------------------------------------------------------------
# Audit export and security-event view.  Both are owner-scoped and pass
# details through the same redaction as the audit list, so an old row
# written before redaction existed still cannot leak a credential.
# ---------------------------------------------------------------------------

_SECURITY_PREFIXES = ("account.", "approval.", "vault.", "browser.",
                      "sandbox.", "tool.")


@router.get("/audit/export")
def export_audit(
    prefix: str | None = Query(default=None, max_length=80),
    limit: int = Query(default=500, ge=1, le=1000),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Portable copy of the caller's audit trail, redacted on the way out."""
    rows = db.scalars(
        _audit_query(user, None, prefix, None)
        .order_by(AuditEvent.created_at.asc(), AuditEvent.id.asc())
        .limit(limit)).all()
    events = [{
        "id": row.id,
        "event_type": row.event_type,
        "task_id": row.task_id,
        "details": redact_sensitive(row.details or {}),
        "created_at": row.created_at.isoformat(),
    } for row in rows]
    return {
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "count": len(events),
        "prefix": prefix,
        "truncated": len(events) >= limit,
        "events": events,
    }


@router.get("/audit/security")
def audit_security_events(
    limit: int = Query(default=100, ge=1, le=500),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Recent security-relevant events plus per-prefix counts."""
    rows = db.scalars(
        select(AuditEvent)
        .where(AuditEvent.user_id == user.id)
        .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
        .limit(1000)).all()
    security = [row for row in rows
                if row.event_type.startswith(_SECURITY_PREFIXES)]
    by_prefix: dict[str, int] = {}
    for row in security:
        head = row.event_type.split(".", 1)[0]
        by_prefix[head] = by_prefix.get(head, 0) + 1
    day_ago = datetime.now(timezone.utc) - timedelta(hours=24)

    def aware(value):
        return value if value.tzinfo else value.replace(
            tzinfo=timezone.utc)

    recent = [row for row in security if aware(row.created_at) >= day_ago]
    return {
        "events": [{
            "id": row.id,
            "event_type": row.event_type,
            "task_id": row.task_id,
            "details": redact_sensitive(row.details or {}),
            "created_at": row.created_at.isoformat(),
        } for row in security[:limit]],
        "count": min(len(security), limit),
        "total_security_events": len(security),
        "by_prefix": by_prefix,
        "recent_24h": len(recent),
        "failed_logins_24h": sum(
            1 for row in recent
            if row.event_type == "account.login_failed"),
    }
