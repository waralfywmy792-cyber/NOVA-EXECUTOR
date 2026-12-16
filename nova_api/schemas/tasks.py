from datetime import datetime, timezone
from enum import StrEnum
from uuid import UUID, uuid4
from pydantic import BaseModel, Field

class TaskStatus(StrEnum):
    QUEUED = "queued"
    REJECTED = "rejected"

class TaskCreate(BaseModel):
    instruction: str = Field(min_length=1, max_length=4000)

class TaskResponse(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    instruction: str
    status: TaskStatus
    message: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
