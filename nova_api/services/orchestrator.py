from uuid import UUID
from nova_api.schemas.tasks import TaskCreate, TaskResponse, TaskStatus
from nova_api.services.policy import is_allowed_request

class Orchestrator:
    """Safe initial task intake; real agent workers are added in later phases."""
    def __init__(self) -> None:
        self._tasks: dict[UUID, TaskResponse] = {}

    def submit(self, payload: TaskCreate) -> TaskResponse:
        allowed = is_allowed_request(payload.instruction)
        task = TaskResponse(
            instruction=payload.instruction,
            status=TaskStatus.QUEUED if allowed else TaskStatus.REJECTED,
            message=("Accepted for planning. Execution workers are not enabled in this phase." if allowed else "Rejected by the initial safety policy."),
        )
        self._tasks[task.id] = task
        return task

    def get(self, task_id: UUID) -> TaskResponse | None:
        return self._tasks.get(task_id)

orchestrator = Orchestrator()
