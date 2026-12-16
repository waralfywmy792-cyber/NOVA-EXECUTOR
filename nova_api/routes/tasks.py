from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select, update
from sqlalchemy.orm import Session
from nova_api.config import settings
from nova_api.db import get_db
from nova_api.models import Task, Approval, AuditEvent, User, VaultSecret
from nova_api.schemas.tasks import TaskCreate, TaskResponse, TaskStatus
from nova_api.services.dependencies import current_user
from nova_api.services.approval import assess_instruction, new_approval_expiry
from nova_api.services.policy import is_allowed_request
from nova_api.services.vault import decrypt_secret
from nova_api.agents.planner import plan

router = APIRouter()

def _task_response(task: Task) -> TaskResponse:
    messages = {
        "rejected":"Rejected by the initial safety policy.",
        "awaiting_approval":"Waiting for explicit human approval.",
        "queued":"Saved and ready for scheduling. No external action has been executed.",
        "scheduled":"Added to the background NOVA worker queue.",
        "running":"NOVA agents are analyzing this task.",
        "completed":"Analysis completed. No external action was executed.",
        "failed":"The analysis run failed. Review the error and try again.",
        "cancelled":"Task cancelled. No further worker result will be stored.",
    }
    runtime = (task.plan or {}).get("_runtime", {})
    return TaskResponse(
        id=UUID(str(task.id)), instruction=task.instruction,
        status=TaskStatus(task.status), message=messages.get(task.status,"Task status updated."),
        created_at=task.created_at, risk=task.risk_level,
        requires_human_approval=task.requires_approval,
        progress=int(task.progress or runtime.get("progress", 0)),
        attempt=int(task.attempts or runtime.get("attempt", 0)),
        priority=int(task.priority or 0),
        stage=task.stage or str(runtime.get("stage", "")),
        available_at=task.available_at,
        result=task.result,
    )

@router.post("/tasks", response_model=TaskResponse, status_code=status.HTTP_202_ACCEPTED)
def create_task(payload: TaskCreate, user: User = Depends(current_user), db: Session = Depends(get_db)) -> TaskResponse:
    allowed = is_allowed_request(payload.instruction)
    decision = assess_instruction(payload.instruction)
    task = Task(
        user_id=user.id, instruction=payload.instruction,
        status="rejected" if not allowed else ("awaiting_approval" if decision.requires_human else "queued"),
        risk_level=decision.risk.value,
        requires_approval=bool(allowed and decision.requires_human),
        plan=plan(payload.instruction),
        priority=payload.priority,
    )
    db.add(task)
    db.flush()
    if task.requires_approval:
        db.add(Approval(task_id=task.id, user_id=user.id, kind="task", reason=decision.reason, expires_at=new_approval_expiry()))
    db.add(AuditEvent(user_id=user.id, task_id=task.id, event_type="task.created",
                      details={"status":task.status,"risk":task.risk_level}))
    db.commit()
    db.refresh(task)
    return _task_response(task)

@router.get("/tasks", response_model=list[TaskResponse])
def list_tasks(user: User = Depends(current_user), db: Session = Depends(get_db)) -> list[TaskResponse]:
    tasks = db.scalars(select(Task).where(Task.user_id == user.id).order_by(Task.created_at.desc()).limit(100)).all()
    return [_task_response(task) for task in tasks]

@router.get("/tasks/{task_id}", response_model=TaskResponse)
def get_task(task_id: UUID, user: User = Depends(current_user), db: Session = Depends(get_db)) -> TaskResponse:
    task = db.scalar(select(Task).where(Task.id == str(task_id), Task.user_id == user.id))
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    return _task_response(task)

@router.post("/tasks/{task_id}/run", response_model=TaskResponse, status_code=status.HTTP_202_ACCEPTED)
def run_task(task_id: UUID, user: User = Depends(current_user), db: Session = Depends(get_db)) -> TaskResponse:
    task = db.scalar(select(Task).where(Task.id == str(task_id), Task.user_id == user.id))
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    if task.status != "queued":
        raise HTTPException(status_code=409, detail="Only queued tasks can be scheduled. High-impact tasks need approval first.")
    if task.requires_approval:
        approval = db.scalar(select(Approval).where(Approval.task_id == task.id, Approval.decision == "approved"))
        if approval is None:
            raise HTTPException(status_code=403, detail="Human approval is required before this task can run.")
    if settings.ai_provider.casefold() not in {"openai", "openai_compatible"}:
        raise HTTPException(status_code=503, detail="Configure NOVA_AI_PROVIDER on the server before scheduling tasks.")
    secret = db.scalar(select(VaultSecret).where(
        VaultSecret.user_id == user.id, VaultSecret.provider == settings.ai_provider, VaultSecret.label == "default", VaultSecret.is_active.is_(True)
    ))
    if secret is not None:
        try:
            decrypt_secret(secret.encrypted_value)
        except ValueError as exc:
            raise HTTPException(status_code=503, detail="Stored provider credential cannot be decrypted; check NOVA_VAULT_ENCRYPTION_KEY.") from exc
    elif not settings.ai_api_key:
        raise HTTPException(status_code=503, detail="Save a provider key in NOVA VAULT or configure NOVA_AI_API_KEY on the server.")
    transition = db.execute(
        update(Task).where(Task.id == str(task_id), Task.user_id == user.id, Task.status == "queued")
        .values(status="scheduled", started_at=None)
    )
    if transition.rowcount != 1:
        db.rollback()
        raise HTTPException(status_code=409, detail="This task has already been scheduled or changed state.")
    db.add(AuditEvent(user_id=user.id, task_id=task.id, event_type="task.analysis.scheduled", details={}))
    db.commit()
    db.refresh(task)
    return _task_response(task)

@router.post("/tasks/{task_id}/cancel", response_model=TaskResponse)
def cancel_task(task_id: UUID, user: User = Depends(current_user), db: Session = Depends(get_db)) -> TaskResponse:
    task = db.scalar(select(Task).where(Task.id == str(task_id), Task.user_id == user.id))
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    cancellable = ("queued", "awaiting_approval", "scheduled", "running")
    transition = db.execute(
        update(Task).where(Task.id == str(task_id), Task.user_id == user.id, Task.status.in_(cancellable))
        .values(status="cancelled", started_at=None)
    )
    if transition.rowcount != 1:
        db.rollback()
        raise HTTPException(status_code=409, detail="This task is already finished or cancelled.")
    db.add(AuditEvent(user_id=user.id, task_id=task.id, event_type="task.cancelled",
                      details={"previous_status":task.status}))
    db.commit()
    db.refresh(task)
    return _task_response(task)
