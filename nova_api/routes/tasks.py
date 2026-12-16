from uuid import UUID
from fastapi import APIRouter, HTTPException, status
from nova_api.schemas.tasks import TaskCreate, TaskResponse
from nova_api.services.orchestrator import orchestrator

router = APIRouter()

@router.post("/tasks", response_model=TaskResponse, status_code=status.HTTP_202_ACCEPTED)
def create_task(payload: TaskCreate) -> TaskResponse:
    return orchestrator.submit(payload)

@router.get("/tasks/{task_id}", response_model=TaskResponse)
def get_task(task_id: UUID) -> TaskResponse:
    task = orchestrator.get(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    return task
