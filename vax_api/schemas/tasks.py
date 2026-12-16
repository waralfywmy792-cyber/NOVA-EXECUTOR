"""Task API schemas plus the shared status/priority vocabulary.

The route layer, worker and UI all need the same answers to "is this task
finished?", "may it be cancelled/run?" and "what does priority 7 mean?", so
those rules live here next to the wire format instead of being re-derived
(and drifting) in each caller.
"""
from datetime import datetime, timezone
from enum import StrEnum
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, field_validator, model_validator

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
    status_label: str = ""
    status_label_ar: str = ""
    next_actions: list[str] = Field(default_factory=list)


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
    average_attempts: float = 0.0
    average_priority: float = 0.0
    created_last_7_days: int = 0
    oldest_active_age_hours: float | None = None
    retryable_failed: int = 0


# ---------------------------------------------------------------------------
# Status vocabulary helpers shared by routes, worker messages and the UI.
# ---------------------------------------------------------------------------

STATUS_LABELS = {
    TaskStatus.QUEUED: ("Queued", "في الانتظار"),
    TaskStatus.SCHEDULED: ("Scheduled", "مجدولة"),
    TaskStatus.AWAITING_APPROVAL: ("Awaiting approval", "بانتظار الموافقة"),
    TaskStatus.RUNNING: ("Running", "قيد التنفيذ"),
    TaskStatus.COMPLETED: ("Completed", "مكتملة"),
    TaskStatus.FAILED: ("Failed", "فشلت"),
    TaskStatus.REJECTED: ("Rejected", "مرفوضة"),
    TaskStatus.CANCELLED: ("Cancelled", "ملغاة"),
}

# Actions a client may sensibly offer for each state.  This mirrors the
# route guards; it never grants anything the routes would refuse.
NEXT_ACTIONS = {
    TaskStatus.QUEUED: ("run", "cancel", "priority", "clone"),
    TaskStatus.SCHEDULED: ("cancel", "priority", "delay", "expedite",
                           "clone"),
    TaskStatus.AWAITING_APPROVAL: ("cancel", "priority", "clone"),
    TaskStatus.RUNNING: ("cancel", "clone"),
    TaskStatus.COMPLETED: ("clone",),
    TaskStatus.FAILED: ("retry", "clone"),
    TaskStatus.REJECTED: ("clone",),
    TaskStatus.CANCELLED: ("clone",),
}


def status_label(status, *, arabic: bool = False) -> str:
    try:
        key = TaskStatus(_status_value(status))
    except ValueError:
        return str(status or "")
    return STATUS_LABELS[key][1 if arabic else 0]


def next_actions(status) -> list[str]:
    try:
        key = TaskStatus(_status_value(status))
    except ValueError:
        return []
    return list(NEXT_ACTIONS[key])


def normalize_instruction(instruction: str) -> str:
    """Canonical form for duplicate detection (case/space-insensitive)."""
    return " ".join(str(instruction or "").casefold().split())


# ---------------------------------------------------------------------------
# Clone, bulk create/action, delay and queue-position payloads.
# ---------------------------------------------------------------------------

MAX_BULK_TASKS = 20


class TaskCloneRequest(BaseModel):
    priority: int | None = Field(
        default=None, ge=PRIORITY_MIN, le=PRIORITY_MAX)


class TaskBulkCreateRequest(BaseModel):
    tasks: list[TaskCreate] = Field(min_length=1, max_length=MAX_BULK_TASKS)


class TaskBulkCreateResponse(BaseModel):
    created: int
    tasks: list[TaskResponse] = Field(default_factory=list)


class TaskBulkActionRequest(BaseModel):
    task_ids: list[UUID] = Field(min_length=1, max_length=MAX_BULK_TASKS)
    action: str = Field(pattern="^(cancel|retry|priority)$")
    priority: int | None = Field(
        default=None, ge=PRIORITY_MIN, le=PRIORITY_MAX)

    @field_validator("task_ids")
    @classmethod
    def _unique_ids(cls, value: list[UUID]) -> list[UUID]:
        seen: set[UUID] = set()
        unique = []
        for item in value:
            if item not in seen:
                seen.add(item)
                unique.append(item)
        return unique


class TaskBulkActionItem(BaseModel):
    task_id: UUID
    ok: bool
    status: str | None = None
    detail: str = ""


class TaskBulkActionResponse(BaseModel):
    action: str
    succeeded: int
    failed: int
    results: list[TaskBulkActionItem] = Field(default_factory=list)


class TaskDelayRequest(BaseModel):
    """Push a scheduled task's availability out by some minutes."""

    delay_minutes: int = Field(ge=1, le=7 * 24 * 60)


class TaskQueuePositionResponse(BaseModel):
    task_id: UUID
    status: str
    scheduled_ready: bool = False
    position: int | None = None
    tasks_ahead: int = 0
    ready_tasks: int = 0
    waiting_tasks: int = 0
    available_at: datetime | None = None
    wait_seconds: float | None = None


class TaskPlanSummaryResponse(BaseModel):
    task_id: UUID
    status: str
    risk: str
    requires_human_approval: bool
    agents: list[str] = Field(default_factory=list)
    intents: list[str] = Field(default_factory=list)
    phases: int = 0
    steps: int = 0
    fingerprint: str | None = None
    execution_enabled: bool = False
    acceptance_criteria: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Lifecycle transitions, search shape and timeline vocabulary.  Routes and
# the worker consult the same transition table so a state the API offers
# can never be one the worker would refuse to move through.
# ---------------------------------------------------------------------------

ALLOWED_TRANSITIONS = {
    TaskStatus.QUEUED: frozenset({
        TaskStatus.SCHEDULED, TaskStatus.AWAITING_APPROVAL,
        TaskStatus.CANCELLED, TaskStatus.REJECTED}),
    TaskStatus.SCHEDULED: frozenset({
        TaskStatus.RUNNING, TaskStatus.QUEUED, TaskStatus.CANCELLED,
        TaskStatus.FAILED}),
    TaskStatus.AWAITING_APPROVAL: frozenset({
        TaskStatus.QUEUED, TaskStatus.SCHEDULED,
        TaskStatus.CANCELLED, TaskStatus.REJECTED}),
    TaskStatus.RUNNING: frozenset({
        TaskStatus.COMPLETED, TaskStatus.FAILED,
        TaskStatus.SCHEDULED, TaskStatus.CANCELLED}),
    TaskStatus.COMPLETED: frozenset(),
    TaskStatus.FAILED: frozenset({TaskStatus.QUEUED, TaskStatus.SCHEDULED}),
    TaskStatus.REJECTED: frozenset(),
    TaskStatus.CANCELLED: frozenset(),
}


def allowed_transitions(status) -> list[str]:
    """Statuses reachable from ``status`` in one step, sorted."""
    try:
        key = TaskStatus(_status_value(status))
    except ValueError:
        return []
    return sorted(item.value for item in ALLOWED_TRANSITIONS[key])


def transition_allowed(current, target) -> bool:
    """True only for a real lifecycle step; staying put is not a step."""
    try:
        source = TaskStatus(_status_value(current))
        destination = TaskStatus(_status_value(target))
    except ValueError:
        return False
    return destination in ALLOWED_TRANSITIONS[source]


def progress_label(progress) -> str:
    """Bucket a 0-100 progress value for badges and stage text."""
    try:
        value = max(0, min(100, int(progress)))
    except (TypeError, ValueError):
        return "unknown"
    if value == 0:
        return "not_started"
    if value < 40:
        return "starting"
    if value < 80:
        return "in_progress"
    if value < 100:
        return "almost_done"
    return "done"


def task_age_bucket(age_hours) -> str:
    """How stale a task is, for queue triage and dashboard grouping."""
    try:
        hours = float(age_hours)
    except (TypeError, ValueError):
        return "unknown"
    if hours < 0:
        return "unknown"
    if hours < 1:
        return "fresh"
    if hours < 24:
        return "today"
    if hours < 24 * 7:
        return "this_week"
    return "older"


class TaskSearchQuery(BaseModel):
    """Validated list filters; mirrors the tasks endpoint parameters."""

    status: TaskStatus | None = None
    risk: str | None = Field(default=None, max_length=16)
    search: str | None = Field(default=None, max_length=200)
    min_priority: int | None = Field(
        default=None, ge=PRIORITY_MIN, le=PRIORITY_MAX)
    requires_approval: bool | None = None
    sort: TaskSort = TaskSort.NEWEST
    limit: int = Field(default=100, ge=1, le=200)
    offset: int = Field(default=0, ge=0)
    created_after: datetime | None = None
    created_before: datetime | None = None

    @field_validator("risk", mode="before")
    @classmethod
    def _known_risk(cls, value):
        if value is None:
            return None
        lowered = str(value).strip().lower()
        if lowered not in RISK_LEVELS:
            raise ValueError(
                f"risk must be one of {', '.join(RISK_LEVELS)}")
        return lowered

    @field_validator("search", mode="before")
    @classmethod
    def _trim_search(cls, value):
        if isinstance(value, str):
            return value.strip() or None
        return value

    @model_validator(mode="after")
    def _ordered_dates(self):
        if (self.created_after is not None
                and self.created_before is not None
                and self.created_after > self.created_before):
            raise ValueError("created_after must not be after created_before")
        return self

    def active_filters(self) -> list[str]:
        """Names of filters actually set, for UI chips and audit detail."""
        names = []
        for field in ("status", "risk", "search", "min_priority",
                      "requires_approval", "created_after",
                      "created_before"):
            if getattr(self, field) is not None:
                names.append(field)
        return names


class TaskTimelineEvent(BaseModel):
    id: int
    event_type: str = Field(max_length=80)
    label_en: str = ""
    label_ar: str = ""
    details: dict = Field(default_factory=dict)
    created_at: datetime


class TaskTimelineResponse(BaseModel):
    task_id: UUID
    status: str
    events: list[TaskTimelineEvent] = Field(default_factory=list)
    count: int = Field(default=0, ge=0)


class TaskNoteRequest(BaseModel):
    note: str = Field(min_length=1, max_length=500)

    @field_validator("note", mode="before")
    @classmethod
    def _strip_note(cls, value):
        return value.strip() if isinstance(value, str) else value


TASK_EVENT_LABELS = {
    "task.created": ("Task created", "اتعملت المهمة"),
    "task.cancelled": ("Task cancelled", "اتلغت المهمة"),
    "task.retried": ("Task retried", "اتعادت المهمة"),
    "task.priority_changed": ("Priority changed", "اتغيّرت الأولوية"),
    "task.delayed": ("Task delayed", "اتأجلت المهمة"),
    "task.expedited": ("Task expedited", "اتقدّمت المهمة"),
    "task.note": ("Note added", "اتضافت ملاحظة"),
    "approval.approved": ("Approved", "اتوافق عليها"),
    "approval.rejected": ("Rejected", "اترفضت"),
    "approval.expired": ("Approval expired", "انتهت الموافقة"),
}


def task_event_label(event_type: str, *, arabic: bool = False) -> str:
    """Bilingual timeline label; unknown events keep their raw name."""
    pair = TASK_EVENT_LABELS.get(str(event_type or ""))
    if pair is None:
        return str(event_type or "")
    return pair[1 if arabic else 0]
