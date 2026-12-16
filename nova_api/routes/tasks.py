from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session
from nova_api.db import get_db
from nova_api.models import Task, Approval, AuditEvent, User
from nova_api.schemas.tasks import TaskCreate, TaskResponse, TaskStatus
from nova_api.services.dependencies import current_user
from nova_api.services.approval import assess_instruction
from nova_api.services.policy import is_allowed_request
from nova_api.agents.planner import plan

router = APIRouter()

def _task_response(task: Task) -> TaskResponse:
    return TaskResponse(
        id=UUID(task.id), instruction=task.instruction,
        status=TaskStatus(task.status),
        message=("Rejected by the initial safety policy." if task.status == "rejected"
                 else "Waiting for explicit human approval." if task.requires_approval
                 else "Saved for planning. No external action has been executed."),
        created_at=task.created_at,
        risk=task.risk_level,
        requires_human_approval=task.requires_approval,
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
    )
    db.add(task)
    db.flush()
    if task.requires_approval:
        db.add(Approval(task_id=task.id))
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
