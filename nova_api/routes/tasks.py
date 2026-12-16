from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from nova_api.agents.planner import plan
from nova_api.config import settings
from nova_api.db import get_db
from nova_api.models import Approval, AuditEvent, Task, User, VaultSecret
from nova_api.schemas.tasks import (
    PRIORITY_LABELS,
    RISK_LEVELS,
    TaskCreate,
    TaskPriorityUpdate,
    TaskResponse,
    TaskSort,
    TaskStatsResponse,
    TaskStatus,
    can_cancel,
    can_retry,
    can_run,
    is_active,
    is_terminal,
    priority_label,
)
from nova_api.services.approval import assess_instruction, new_approval_expiry
from nova_api.services.dependencies import current_user
from nova_api.services.policy import is_allowed_request
from nova_api.services.vault import decrypt_secret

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
        priority_label=priority_label(task.priority),
        is_terminal=is_terminal(task.status),
        is_active=is_active(task.status),
        can_cancel=can_cancel(task.status),
        can_run=can_run(task.status),
        can_retry=can_retry(task.status),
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
                      details={"status":task.status,"risk":task.risk_level,
                               "priority":task.priority,
                               "requires_approval":task.requires_approval,
                               "agents":[a["key"] for a in task.plan.get("agents", [])],
                               "plan_fingerprint":task.plan.get("fingerprint")}))
    db.commit()
    db.refresh(task)
    return _task_response(task)

def _own_task(db: Session, user: User, task_id: UUID) -> Task:
    task = db.scalar(select(Task).where(
        Task.id == str(task_id), Task.user_id == user.id))
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    return task


@router.get("/tasks", response_model=list[TaskResponse])
def list_tasks(
    status_filter: TaskStatus | None = Query(default=None, alias="status"),
    risk: str | None = Query(default=None),
    search: str | None = Query(default=None, max_length=200),
    min_priority: int | None = Query(default=None, ge=-10, le=10),
    requires_approval: bool | None = Query(default=None),
    sort: TaskSort = Query(default=TaskSort.NEWEST),
    limit: int = Query(default=100, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(current_user), db: Session = Depends(get_db),
) -> list[TaskResponse]:
    """Own tasks only, optionally filtered/sorted/paginated.

    Defaults reproduce the original behaviour (newest first, max 100).
    """
    if risk is not None and risk.lower() not in RISK_LEVELS:
        raise HTTPException(status_code=400,
                            detail=f"risk must be one of {', '.join(RISK_LEVELS)}")
    query = select(Task).where(Task.user_id == user.id)
    if status_filter is not None:
        query = query.where(Task.status == status_filter.value)
    if risk is not None:
        query = query.where(Task.risk_level == risk.lower())
    if search:
        needle = f"%{search.strip().lower()}%"
        query = query.where(func.lower(Task.instruction).like(needle))
    if min_priority is not None:
        query = query.where(Task.priority >= min_priority)
    if requires_approval is not None:
        query = query.where(Task.requires_approval.is_(requires_approval))
    ordering = {
        TaskSort.NEWEST: (Task.created_at.desc(),),
        TaskSort.OLDEST: (Task.created_at.asc(),),
        TaskSort.PRIORITY: (Task.priority.desc(), Task.created_at.asc()),
        TaskSort.PROGRESS: (Task.progress.desc(), Task.created_at.desc()),
    }[sort]
    tasks = db.scalars(query.order_by(*ordering)
                       .limit(limit).offset(offset)).all()
    return [_task_response(task) for task in tasks]


@router.get("/tasks/stats", response_model=TaskStatsResponse)
def task_stats(user: User = Depends(current_user),
               db: Session = Depends(get_db)) -> TaskStatsResponse:
    """Aggregate counts over all of the user's tasks (no task bodies)."""
    rows = db.execute(
        select(Task.status, Task.risk_level, Task.priority,
               Task.attempts, Task.progress, Task.available_at)
        .where(Task.user_id == user.id)).all()
    now = datetime.now(timezone.utc)
    by_status = {s.value: 0 for s in TaskStatus}
    by_risk = {level: 0 for level in RISK_LEVELS}
    by_priority = {label: 0 for label in PRIORITY_LABELS}
    attempts = progress_total = ready = waiting = 0
    for status_value, risk_level, priority, task_attempts, progress, available in rows:
        if status_value in by_status:
            by_status[status_value] += 1
        if risk_level in by_risk:
            by_risk[risk_level] += 1
        by_priority[priority_label(priority)] += 1
        attempts += int(task_attempts or 0)
        progress_total += int(progress or 0)
        if status_value == "scheduled":
            available_utc = available
            if available_utc is not None and available_utc.tzinfo is None:
                available_utc = available_utc.replace(tzinfo=timezone.utc)
            if available_utc is None or available_utc <= now:
                ready += 1
            else:
                waiting += 1
    total = len(rows)
    finished = by_status["completed"] + by_status["failed"]
    return TaskStatsResponse(
        total=total, by_status=by_status, by_risk=by_risk,
        by_priority_label=by_priority,
        active=sum(by_status[s.value] for s in TaskStatus if is_active(s)),
        terminal=sum(by_status[s.value] for s in TaskStatus if is_terminal(s)),
        awaiting_approval=by_status["awaiting_approval"],
        scheduled_ready=ready, scheduled_waiting=waiting,
        total_attempts=attempts,
        average_progress=round(progress_total / total, 2) if total else 0.0,
        completion_rate=round(by_status["completed"] / finished, 4) if finished else 0.0,
        failure_rate=round(by_status["failed"] / finished, 4) if finished else 0.0,
    )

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


@router.post("/tasks/{task_id}/priority", response_model=TaskResponse)
def update_task_priority(task_id: UUID, payload: TaskPriorityUpdate,
                         user: User = Depends(current_user),
                         db: Session = Depends(get_db)) -> TaskResponse:
    """Reprioritize a task that has not finished yet."""
    task = _own_task(db, user, task_id)
    if is_terminal(task.status):
        raise HTTPException(
            status_code=409,
            detail="Finished tasks cannot be reprioritized.")
    previous = task.priority
    task.priority = payload.priority
    db.add(AuditEvent(user_id=user.id, task_id=task.id,
                      event_type="task.priority_changed",
                      details={"previous_priority": previous,
                               "priority": payload.priority,
                               "priority_label": priority_label(payload.priority)}))
    db.commit()
    db.refresh(task)
    return _task_response(task)


@router.post("/tasks/{task_id}/retry", response_model=TaskResponse,
             status_code=status.HTTP_202_ACCEPTED)
def retry_task(task_id: UUID, user: User = Depends(current_user),
               db: Session = Depends(get_db)) -> TaskResponse:
    """Send a failed task back to queued with a clean runtime state.

    Approval-gated tasks still need their approved approval on record;
    retrying never bypasses the human gate, and cancelled tasks cannot
    be resurrected here.
    """
    task = _own_task(db, user, task_id)
    if not can_retry(task.status):
        raise HTTPException(
            status_code=409,
            detail="Only failed tasks can be retried.")
    if task.requires_approval:
        approval = db.scalar(select(Approval).where(
            Approval.task_id == task.id, Approval.decision == "approved"))
        if approval is None:
            raise HTTPException(
                status_code=403,
                detail="Human approval is required before this task can run.")
    transition = db.execute(
        update(Task).where(Task.id == str(task_id),
                           Task.user_id == user.id,
                           Task.status == "failed")
        .values(status="queued", progress=0, stage="",
                available_at=None, started_at=None, result=None))
    if transition.rowcount != 1:
        db.rollback()
        raise HTTPException(status_code=409,
                            detail="This task has already changed state.")
    db.add(AuditEvent(user_id=user.id, task_id=task.id,
                      event_type="task.retried",
                      details={"previous_attempts": int(task.attempts or 0)}))
    db.commit()
    db.refresh(task)
    return _task_response(task)


@router.get("/tasks/{task_id}/audit")
def task_audit(task_id: UUID,
               limit: int = Query(default=100, ge=1, le=200),
               user: User = Depends(current_user),
               db: Session = Depends(get_db)):
    """Audit trail for one own task, oldest first (a timeline)."""
    task = _own_task(db, user, task_id)
    rows = db.scalars(select(AuditEvent).where(
        AuditEvent.user_id == user.id, AuditEvent.task_id == task.id,
    ).order_by(AuditEvent.created_at.asc(), AuditEvent.id.asc())
        .limit(limit)).all()
    return {
        "task_id": task.id,
        "status": task.status,
        "events": [{
            "id": row.id,
            "event_type": row.event_type,
            "details": row.details or {},
            "created_at": row.created_at.isoformat(),
        } for row in rows],
    }
