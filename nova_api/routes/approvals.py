"""Human decisions for high-impact task plans; approval never executes a task."""
from datetime import datetime, timezone
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session
from nova_api.db import get_db
from nova_api.models import Task, Approval, AuditEvent, User
from nova_api.services.dependencies import current_user

router = APIRouter()

class ApprovalDecision(BaseModel):
    decision: str

@router.get("/approvals")
def list_approvals(user: User = Depends(current_user), db: Session = Depends(get_db)):
    rows = db.execute(
        select(Approval, Task).join(Task, Approval.task_id == Task.id)
        .where(Task.user_id == user.id).order_by(Approval.created_at.desc()).limit(100)
    ).all()
    return [{"id": a.id, "task_id": t.id, "instruction": t.instruction,
             "decision": a.decision, "created_at": a.created_at.isoformat()} for a,t in rows]

@router.post("/approvals/{approval_id}")
def decide_approval(approval_id: UUID, payload: ApprovalDecision,
                    user: User = Depends(current_user), db: Session = Depends(get_db)):
    if payload.decision not in {"approved", "rejected"}:
        raise HTTPException(status_code=422, detail="Decision must be approved or rejected.")
    row = db.execute(
        select(Approval, Task).join(Task, Approval.task_id == Task.id)
        .where(Approval.id == str(approval_id), Task.user_id == user.id)
    ).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Approval not found.")
    approval, task = row
    if approval.decision != "pending":
        raise HTTPException(status_code=409, detail="This approval has already been decided.")
    approval.decision = payload.decision
    approval.decided_at = datetime.now(timezone.utc)
    task.status = "queued" if payload.decision == "approved" else "rejected"
    db.add(AuditEvent(user_id=user.id, task_id=task.id,
                      event_type="task.approval." + payload.decision,
                      details={"approval_id":approval.id}))
    db.commit()
    return {"approval_id":approval.id,"decision":approval.decision,"task_status":task.status,
            "execution_started":False,
            "message":"Approval recorded. No worker is enabled, so no external action was executed."}
