"""Task API schemas plus the shared status/priority vocabulary.

The route layer, worker and UI all need the same answers to "is this task
finished?", "may it be cancelled/run?" and "what does priority 7 mean?", so
those rules live here next to the wire format instead of being re-derived
(and drifting) in each caller.
"""
from datetime import datetime, timezone
from enum import StrEnum
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, field_validator

PRIORITY_MIN = -10
PRIORITY_MAX = 10


class TaskStatus(StrEnum):
    QUEUED = "queued"
    SCHEDULED = "scheduled"
    AWAITING_APPROVAL = "awaiting_approval"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    REJECTED = "rejected"
    CANCELLED = "cancelled"


# Terminal tasks never move again; active tasks are still in flight.
TERMINAL_STATUSES = frozenset({
    TaskStatus.COMPLETED, TaskStatus.FAILED,
    TaskStatus.REJECTED, TaskStatus.CANCELLED,
})
ACTIVE_STATUSES = frozenset({
    TaskStatus.QUEUED, TaskStatus.SCHEDULED,
    TaskStatus.AWAITING_APPROVAL, TaskStatus.RUNNING,
})
# A task may be cancelled from any active state, (re)run only from queued,
# and retried only after a failure (a cancelled task stays cancelled so a
# stray retry cannot resurrect work the user explicitly stopped).
CANCELLABLE_STATUSES = ACTIVE_STATUSES
RETRYABLE_STATUSES = frozenset({TaskStatus.FAILED})


def _status_value(status) -> str:
    return str(getattr(status, "value", status) or "").strip().lower()


def is_terminal(status) -> bool:
    return _status_value(status) in {s.value for s in TERMINAL_STATUSES}


def is_active(status) -> bool:
    return _status_value(status) in {s.value for s in ACTIVE_STATUSES}


def can_cancel(status) -> bool:
    return _status_value(status) in {s.value for s in CANCELLABLE_STATUSES}


def can_run(status) -> bool:
    return _status_value(status) == TaskStatus.QUEUED.value


def can_retry(status) -> bool:
    return _status_value(status) in {s.value for s in RETRYABLE_STATUSES}


def clamp_priority(priority) -> int:
    """Priority coerced into the supported band; junk becomes neutral 0."""
    try:
        value = int(priority)
    except (TypeError, ValueError):
        return 0
    return max(PRIORITY_MIN, min(PRIORITY_MAX, value))


def priority_label(priority) -> str:
    """Human band for a numeric priority (UI badges, stats buckets)."""
    value = clamp_priority(priority)
    if value >= 8:
        return "urgent"
    if value >= 4:
        return "high"
    if value >= 1:
        return "elevated"
    if value == 0:
        return "normal"
    if value >= -4:
        return "low"
    return "background"


PRIORITY_LABELS = ("urgent", "high", "elevated", "normal", "low", "background")
RISK_LEVELS = ("low", "medium", "high", "critical")


class TaskSort(StrEnum):
    """List orderings the tasks endpoint accepts."""

    NEWEST = "newest"
    OLDEST = "oldest"
    PRIORITY = "priority"
    PROGRESS = "progress"


class TaskCreate(BaseModel):
    instruction: str = Field(min_length=1, max_length=4000)
    priority: int = Field(default=0, ge=PRIORITY_MIN, le=PRIORITY_MAX)

    @field_validator("instruction", mode="before")
    @classmethod
    def _strip_instruction(cls, value):
        # Whitespace-only instructions are empty instructions; strip once
        # here so storage, planning and search all see the same text.
        if isinstance(value, str):
            return value.strip()
        return value


class TaskPriorityUpdate(BaseModel):
    priority: int = Field(ge=PRIORITY_MIN, le=PRIORITY_MAX)


class TaskResponse(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    instruction: str
    status: TaskStatus
    message: str
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc))
    risk: str = "low"
    requires_human_approval: bool = False
    progress: int = Field(default=0, ge=0, le=100)
    attempt: int = Field(default=0, ge=0)
    priority: int = 0
    stage: str = ""
    available_at: datetime | None = None
    result: dict | None = None
    # Derived convenience fields (additive; older clients ignore them).
    priority_label: str = "normal"
    is_terminal: bool = False
    is_active: bool = True
    can_cancel: bool = False
    can_run: bool = False
    can_retry: bool = False


class TaskStatsResponse(BaseModel):
    """Per-user task aggregates for dashboards (counts, not task bodies)."""

    total: int = 0
    by_status: dict[str, int] = Field(default_factory=dict)
    by_risk: dict[str, int] = Field(default_factory=dict)
    by_priority_label: dict[str, int] = Field(default_factory=dict)
    active: int = 0
    terminal: int = 0
    awaiting_approval: int = 0
    scheduled_ready: int = 0
    scheduled_waiting: int = 0
    total_attempts: int = 0
    average_progress: float = 0.0
    completion_rate: float = 0.0
    failure_rate: float = 0.0
