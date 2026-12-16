from uuid import UUID

from nova_api.schemas.tasks import TaskCreate, TaskResponse, TaskStatus
from nova_api.services.approval import RiskLevel, assess_instruction
from nova_api.services.policy import is_allowed_request


class Orchestrator:
    """Safe task intake; this phase does not execute external actions."""

    def __init__(self) -> None:
        self._tasks: dict[UUID, TaskResponse] = {}

    def submit(self, payload: TaskCreate) -> TaskResponse:
        instruction = payload.instruction.strip()
        allowed = is_allowed_request(instruction)
        decision = assess_instruction(instruction)

        if not allowed:
            status = TaskStatus.REJECTED
            message = "Rejected by the safety policy."
        elif decision.requires_human:
            status = TaskStatus.PENDING_APPROVAL
            message = "Waiting for explicit human approval. No action has been executed."
        else:
            status = TaskStatus.QUEUED
            message = "Accepted for planning only. Execution workers are not enabled."

        task = TaskResponse(
            instruction=instruction,
            status=status,
            message=message,
            risk_level=decision.risk.value,
            requires_approval=decision.requires_human,
        )
        self._tasks[task.id] = task
        return task

    def get(self, task_id: UUID) -> TaskResponse | None:
        return self._tasks.get(task_id)


orchestrator = Orchestrator()
