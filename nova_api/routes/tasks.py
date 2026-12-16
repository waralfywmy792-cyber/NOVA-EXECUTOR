from datetime import datetime, timedelta, timezone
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
    TaskBulkActionItem,
    TaskBulkActionRequest,
    TaskBulkActionResponse,
    TaskBulkCreateRequest,
    TaskBulkCreateResponse,
    TaskCloneRequest,
    TaskCreate,
    TaskDelayRequest,
    TaskNoteRequest,
    TaskPlanSummaryResponse,
    TaskPriorityUpdate,
    TaskQueuePositionResponse,
    TaskResponse,
    TaskSort,
    TaskStatsResponse,
    TaskStatus,
    TaskTimelineEvent,
    TaskTimelineResponse,
    can_cancel,
    can_retry,
    can_run,
    is_active,
    is_terminal,
    next_actions,
    normalize_instruction,
    priority_label,
    status_label,
    task_event_label,
)
from nova_api.services.approval import assess_instruction, new_approval_expiry
from nova_api.services.dependencies import current_user
from nova_api.services.policy import is_allowed_request, redact_sensitive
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
        status_label=status_label(task.status),
        status_label_ar=status_label(task.status, arabic=True),
        next_actions=next_actions(task.status),
    )

def _create_task_record(db: Session, user: User, instruction: str,
                        priority: int, *, source: str = "api",
                        cloned_from: str | None = None) -> Task:
    """Create one task with policy, approval gate, plan and audit.

    Shared by single create, clone and bulk create so every entry point
    applies exactly the same safety assessment.  Caller commits.
    """
    allowed = is_allowed_request(instruction)
    decision = assess_instruction(instruction)
    task = Task(
        user_id=user.id, instruction=instruction,
        status="rejected" if not allowed else (
            "awaiting_approval" if decision.requires_human else "queued"),
        risk_level=decision.risk.value,
        requires_approval=bool(allowed and decision.requires_human),
        plan=plan(instruction),
        priority=priority,
    )
    db.add(task)
    db.flush()
    if task.requires_approval:
        db.add(Approval(task_id=task.id, user_id=user.id, kind="task",
                        reason=decision.reason,
                        expires_at=new_approval_expiry()))
    details = {"status": task.status, "risk": task.risk_level,
               "priority": task.priority,
               "requires_approval": task.requires_approval,
               "agents": [a["key"] for a in task.plan.get("agents", [])],
               "plan_fingerprint": task.plan.get("fingerprint"),
               "source": source}
    if cloned_from:
        details["cloned_from"] = cloned_from
    db.add(AuditEvent(user_id=user.id, task_id=task.id,
                      event_type="task.created", details=details))
    return task


@router.post("/tasks", response_model=TaskResponse, status_code=status.HTTP_202_ACCEPTED)
def create_task(payload: TaskCreate, user: User = Depends(current_user), db: Session = Depends(get_db)) -> TaskResponse:
    task = _create_task_record(db, user, payload.instruction,
                               payload.priority)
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
               Task.attempts, Task.progress, Task.available_at,
               Task.created_at)
        .where(Task.user_id == user.id)).all()
    now = datetime.now(timezone.utc)
    by_status = {s.value: 0 for s in TaskStatus}
    by_risk = {level: 0 for level in RISK_LEVELS}
    by_priority = {label: 0 for label in PRIORITY_LABELS}
    attempts = progress_total = ready = waiting = 0
    priority_total = recent = 0
    oldest_active = None
    week_ago = now - timedelta(days=7)
    for (status_value, risk_level, priority, task_attempts, progress,
         available, created) in rows:
        if status_value in by_status:
            by_status[status_value] += 1
        if risk_level in by_risk:
            by_risk[risk_level] += 1
        by_priority[priority_label(priority)] += 1
        attempts += int(task_attempts or 0)
        progress_total += int(progress or 0)
        priority_total += int(priority or 0)
        if created is not None:
            created_utc = created if created.tzinfo else \
                created.replace(tzinfo=timezone.utc)
            if created_utc >= week_ago:
                recent += 1
            if is_active(status_value) and (
                    oldest_active is None or created_utc < oldest_active):
                oldest_active = created_utc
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
        average_attempts=round(attempts / total, 2) if total else 0.0,
        average_priority=round(priority_total / total, 2) if total else 0.0,
        created_last_7_days=recent,
        oldest_active_age_hours=(
            round((now - oldest_active).total_seconds() / 3600, 2)
            if oldest_active else None),
        retryable_failed=by_status["failed"],
    )

@router.get("/tasks/duplicates")
def task_duplicates(user: User = Depends(current_user),
                    db: Session = Depends(get_db)):
    """Groups of own tasks sharing the same normalized instruction."""
    rows = db.scalars(select(Task).where(Task.user_id == user.id)
                      .order_by(Task.created_at.asc())).all()
    groups: dict[str, list[Task]] = {}
    for row in rows:
        groups.setdefault(normalize_instruction(row.instruction),
                          []).append(row)
    duplicates = [{
        "instruction": members[0].instruction,
        "count": len(members),
        "task_ids": [member.id for member in members],
        "statuses": [member.status for member in members],
    } for members in groups.values() if len(members) > 1]
    duplicates.sort(key=lambda group: -group["count"])
    return {"groups": duplicates, "duplicate_tasks": sum(
        group["count"] for group in duplicates)}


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



@router.post("/tasks/bulk", response_model=TaskBulkCreateResponse,
             status_code=status.HTTP_202_ACCEPTED)
def bulk_create_tasks(payload: TaskBulkCreateRequest,
                      user: User = Depends(current_user),
                      db: Session = Depends(get_db)):
    """Create up to 20 tasks; each gets its own policy/approval check."""
    created = [_create_task_record(db, user, item.instruction,
                                   item.priority, source="bulk")
               for item in payload.tasks]
    db.commit()
    for task in created:
        db.refresh(task)
    return TaskBulkCreateResponse(
        created=len(created),
        tasks=[_task_response(task) for task in created])


@router.post("/tasks/bulk-action", response_model=TaskBulkActionResponse)
def bulk_task_action(payload: TaskBulkActionRequest,
                     user: User = Depends(current_user),
                     db: Session = Depends(get_db)):
    """Cancel, retry or reprioritize several own tasks in one call.

    Every id is reported individually; a foreign or ineligible task
    fails its own entry without blocking the rest, and retry still
    requires an approved approval for gated tasks.
    """
    if payload.action == "priority" and payload.priority is None:
        raise HTTPException(status_code=422,
                            detail="priority is required for this action")
    results: list[TaskBulkActionItem] = []
    for task_id in payload.task_ids:
        task = db.scalar(select(Task).where(
            Task.id == str(task_id), Task.user_id == user.id))
        if task is None:
            results.append(TaskBulkActionItem(
                task_id=task_id, ok=False, detail="Task not found"))
            continue
        ok, detail = True, ""
        if payload.action == "cancel":
            if can_cancel(task.status):
                previous, task.status = task.status, "cancelled"
                task.started_at = None
                db.add(AuditEvent(
                    user_id=user.id, task_id=task.id,
                    event_type="task.cancelled",
                    details={"previous_status": previous, "bulk": True}))
            else:
                ok, detail = False, "Task is already finished or cancelled."
        elif payload.action == "retry":
            if not can_retry(task.status):
                ok, detail = False, "Only failed tasks can be retried."
            elif task.requires_approval and db.scalar(select(Approval).where(
                    Approval.task_id == task.id,
                    Approval.decision == "approved")) is None:
                ok, detail = False, "Human approval is required first."
            else:
                task.status, task.progress, task.stage = "queued", 0, ""
                task.available_at = task.started_at = task.result = None
                db.add(AuditEvent(
                    user_id=user.id, task_id=task.id,
                    event_type="task.retried",
                    details={"previous_attempts": int(task.attempts or 0),
                             "bulk": True}))
        else:  # priority
            if is_terminal(task.status):
                ok, detail = False, "Finished tasks cannot be reprioritized."
            else:
                previous, task.priority = task.priority, payload.priority
                db.add(AuditEvent(
                    user_id=user.id, task_id=task.id,
                    event_type="task.priority_changed",
                    details={"previous_priority": previous,
                             "priority": payload.priority, "bulk": True}))
        results.append(TaskBulkActionItem(
            task_id=task_id, ok=ok, status=task.status, detail=detail))
    db.commit()
    succeeded = sum(1 for item in results if item.ok)
    return TaskBulkActionResponse(
        action=payload.action, succeeded=succeeded,
        failed=len(results) - succeeded, results=results)


@router.post("/tasks/{task_id}/clone", response_model=TaskResponse,
             status_code=status.HTTP_202_ACCEPTED)
def clone_task(task_id: UUID, payload: TaskCloneRequest,
               user: User = Depends(current_user),
               db: Session = Depends(get_db)) -> TaskResponse:
    """Re-submit an own task's instruction as a fresh task.

    The clone is assessed from scratch: a gated instruction needs a new
    approval and a blocked one is rejected again.
    """
    source = _own_task(db, user, task_id)
    priority = source.priority if payload.priority is None \
        else payload.priority
    clone = _create_task_record(db, user, source.instruction, priority,
                                source="clone", cloned_from=source.id)
    db.commit()
    db.refresh(clone)
    return _task_response(clone)


def _scheduled_task(db: Session, user: User, task_id: UUID) -> Task:
    task = _own_task(db, user, task_id)
    if task.status != "scheduled":
        raise HTTPException(
            status_code=409,
            detail="Only scheduled tasks can be delayed or expedited.")
    return task


@router.post("/tasks/{task_id}/delay", response_model=TaskResponse)
def delay_task(task_id: UUID, payload: TaskDelayRequest,
               user: User = Depends(current_user),
               db: Session = Depends(get_db)) -> TaskResponse:
    """Snooze a scheduled task; the worker honours ``available_at``."""
    task = _scheduled_task(db, user, task_id)
    now = datetime.now(timezone.utc)
    base = task.available_at
    if base is not None and base.tzinfo is None:
        base = base.replace(tzinfo=timezone.utc)
    task.available_at = max(base or now, now) + timedelta(
        minutes=payload.delay_minutes)
    db.add(AuditEvent(user_id=user.id, task_id=task.id,
                      event_type="task.delayed",
                      details={"delay_minutes": payload.delay_minutes,
                               "available_at": task.available_at.isoformat()}))
    db.commit()
    db.refresh(task)
    return _task_response(task)


@router.post("/tasks/{task_id}/expedite", response_model=TaskResponse)
def expedite_task(task_id: UUID, user: User = Depends(current_user),
                  db: Session = Depends(get_db)) -> TaskResponse:
    """Make a delayed scheduled task available to the worker now."""
    task = _scheduled_task(db, user, task_id)
    task.available_at = None
    db.add(AuditEvent(user_id=user.id, task_id=task.id,
                      event_type="task.expedited", details={}))
    db.commit()
    db.refresh(task)
    return _task_response(task)


@router.get("/tasks/{task_id}/queue-position",
            response_model=TaskQueuePositionResponse)
def task_queue_position(task_id: UUID, user: User = Depends(current_user),
                        db: Session = Depends(get_db)):
    """Where an own scheduled task stands among ready scheduled work.

    Counts only (no other user's task is identified): ready tasks with
    higher priority, or equal priority created earlier, are ahead.
    """
    def aware(value):
        if value is None:
            return None
        return value if value.tzinfo else value.replace(
            tzinfo=timezone.utc)

    task = _own_task(db, user, task_id)
    now = datetime.now(timezone.utc)
    scheduled = db.scalars(select(Task).where(
        Task.status == "scheduled")).all()
    ready_rows = [row for row in scheduled
                  if aware(row.available_at) is None
                  or aware(row.available_at) <= now]
    is_ready = task.status == "scheduled" and task in ready_rows
    ahead = 0
    if is_ready:
        created = aware(task.created_at)
        for row in ready_rows:
            if row.id == task.id:
                continue
            row_created = aware(row.created_at)
            if int(row.priority or 0) > int(task.priority or 0) or (
                    int(row.priority or 0) == int(task.priority or 0)
                    and created is not None and row_created is not None
                    and row_created < created):
                ahead += 1
    available = aware(task.available_at)
    wait = max(0.0, (available - now).total_seconds()) \
        if task.status == "scheduled" and available else None
    return TaskQueuePositionResponse(
        task_id=UUID(str(task.id)), status=task.status,
        scheduled_ready=is_ready,
        position=ahead + 1 if is_ready else None,
        tasks_ahead=ahead, ready_tasks=len(ready_rows),
        waiting_tasks=len(scheduled) - len(ready_rows),
        available_at=task.available_at, wait_seconds=wait)

@router.get("/tasks/{task_id}/plan", response_model=TaskPlanSummaryResponse)
def task_plan_summary(task_id: UUID, user: User = Depends(current_user),
                      db: Session = Depends(get_db)):
    """The stored plan's shape for one own task (no execution)."""
    task = _own_task(db, user, task_id)
    plan_data = task.plan or {}
    agents = [str(agent.get("key")) for agent in plan_data.get("agents", [])
              if isinstance(agent, dict) and agent.get("key")]
    intents = [str(item.get("key")) for item in plan_data.get("intents", [])
               if isinstance(item, dict) and item.get("key")]
    criteria = [str(item) for item in
                plan_data.get("acceptance_criteria", [])][:20]
    return TaskPlanSummaryResponse(
        task_id=UUID(str(task.id)), status=task.status,
        risk=task.risk_level,
        requires_human_approval=bool(task.requires_approval),
        agents=agents, intents=intents,
        phases=len(plan_data.get("phases", [])),
        steps=len(plan_data.get("steps", [])),
        fingerprint=plan_data.get("fingerprint"),
        execution_enabled=bool(plan_data.get("execution_enabled", False)),
        acceptance_criteria=criteria)


@router.get("/tasks/{task_id}/timeline",
            response_model=TaskTimelineResponse)
def task_timeline(task_id: UUID, user: User = Depends(current_user),
                  db: Session = Depends(get_db)):
    """Chronological audit story of one own task, details redacted."""
    task = _own_task(db, user, task_id)
    rows = db.scalars(
        select(AuditEvent)
        .where(AuditEvent.user_id == user.id,
               AuditEvent.task_id == task.id)
        .order_by(AuditEvent.created_at.asc(), AuditEvent.id.asc())
        .limit(500)).all()
    events = [TaskTimelineEvent(
        id=row.id,
        event_type=row.event_type,
        label_en=task_event_label(row.event_type),
        label_ar=task_event_label(row.event_type, arabic=True),
        details=redact_sensitive(row.details or {}),
        created_at=row.created_at,
    ) for row in rows]
    return TaskTimelineResponse(
        task_id=UUID(str(task.id)), status=task.status,
        events=events, count=len(events))


@router.post("/tasks/{task_id}/note", status_code=status.HTTP_201_CREATED)
def add_task_note(task_id: UUID, payload: TaskNoteRequest,
                  user: User = Depends(current_user),
                  db: Session = Depends(get_db)):
    """Attach an owner note to one own task's timeline.

    Notes live in the audit trail, so they inherit its owner scoping
    and redaction; a foreign task id is a plain 404.
    """
    task = _own_task(db, user, task_id)
    event = AuditEvent(
        user_id=user.id, task_id=task.id, event_type="task.note",
        details={"note": payload.note})
    db.add(event)
    db.commit()
    db.refresh(event)
    return {
        "id": event.id,
        "task_id": task.id,
        "event_type": event.event_type,
        "label_en": task_event_label(event.event_type),
        "label_ar": task_event_label(event.event_type, arabic=True),
        "note": payload.note,
        "created_at": event.created_at.isoformat(),
    }
