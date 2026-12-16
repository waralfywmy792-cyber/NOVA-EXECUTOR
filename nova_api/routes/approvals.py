"""Human approvals for high-impact tasks and high-risk tools.

Approvals expire, carry a reason for the decision, are scoped to their owner,
and every step (requested, decided, expired, executed) hits the audit log.
Approving a task only queues it; approving a tool lets it run exactly once
through POST /approvals/{id}/execute.
"""
from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from nova_api.db import get_db
from nova_api.models import Approval, AuditEvent, Task, User
from nova_api.services.approval import is_expired
from nova_api.services.dependencies import current_user
from nova_api.services.tools import ToolError, run_tool

router = APIRouter()


class ApprovalDecision(BaseModel):
    decision: str = Field(pattern=r"^(approved|rejected)$")
    reason: str = Field(default="", max_length=500)


def _sweep_expired(db: Session, user: User) -> None:
    rows = db.scalars(select(Approval).where(
        Approval.decision == "pending",
        or_(Approval.user_id == user.id,
            Approval.task_id.in_(select(Task.id).where(Task.user_id == user.id))),
    )).all()
    changed = False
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
            changed = True
    if changed:
        db.commit()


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
        "tool_args": approval.tool_args or {},
        "reason": approval.reason,
        "decision": approval.decision,
        "decision_reason": approval.decision_reason,
        "expires_at": approval.expires_at.isoformat() if approval.expires_at else None,
        "executed_at": approval.executed_at.isoformat() if approval.executed_at else None,
        "created_at": approval.created_at.isoformat(),
        "decided_at": approval.decided_at.isoformat() if approval.decided_at else None,
    }


@router.get("/approvals")
def list_approvals(user: User = Depends(current_user), db: Session = Depends(get_db)):
    _sweep_expired(db, user)
    rows = db.scalars(select(Approval).where(
        or_(Approval.user_id == user.id,
            Approval.task_id.in_(select(Task.id).where(Task.user_id == user.id)))
    ).order_by(Approval.created_at.desc()).limit(100)).all()
    return [_public(db, row) for row in rows]


@router.post("/approvals/{approval_id}")
def decide_approval(
    approval_id: UUID,
    payload: ApprovalDecision,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    _sweep_expired(db, user)
    approval = _own(db, user, str(approval_id))
    if approval.decision == "expired":
        raise HTTPException(status_code=410, detail="This approval has expired.")
    if approval.decision != "pending":
        raise HTTPException(status_code=409, detail="This approval has already been decided.")
    approval.decision = payload.decision
    approval.decision_reason = payload.reason.strip()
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
                 "tool": approval.tool_name, "reason": approval.decision_reason},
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
        result = run_tool(approval.tool_name, approval.tool_args or {}, approved=True)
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
                 "permission": result["permission"]},
    ))
    db.commit()
    return {"approval_id": approval.id, **result}


@router.get("/audit")
def list_audit(user: User = Depends(current_user), db: Session = Depends(get_db)):
    rows = db.scalars(select(AuditEvent).where(
        AuditEvent.user_id == user.id
    ).order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc()).limit(200)).all()
    return [{
        "id": row.id,
        "event_type": row.event_type,
        "task_id": row.task_id,
        "details": row.details or {},
        "created_at": row.created_at.isoformat(),
    } for row in rows]
