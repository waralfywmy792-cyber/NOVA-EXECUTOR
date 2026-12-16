from datetime import datetime, timezone
from enum import StrEnum
from uuid import UUID, uuid4
from pydantic import BaseModel, Field

class TaskStatus(StrEnum):
    QUEUED = "queued"
    SCHEDULED = "scheduled"
    AWAITING_APPROVAL = "awaiting_approval"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    REJECTED = "rejected"
    CANCELLED = "cancelled"

class TaskCreate(BaseModel):
    instruction: str = Field(min_length=1, max_length=4000)
    priority: int = Field(default=0, ge=-10, le=10)

class TaskResponse(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    instruction: str
    status: TaskStatus
    message: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    risk: str = "low"
    requires_human_approval: bool = False
    progress: int = Field(default=0, ge=0, le=100)
    attempt: int = Field(default=0, ge=0)
    priority: int = 0
    stage: str = ""
    available_at: datetime | None = None
    result: dict | None = None
