from typing import Literal
from uuid import UUID
from pydantic import BaseModel, Field

class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)

class ChatRequest(BaseModel):
    messages: list[ChatMessage] = Field(min_length=1, max_length=20)
    conversation_id: UUID | None = None

class ChatResponse(BaseModel):
    reply: str
    model: str
    conversation_id: UUID

class ConversationSummary(BaseModel):
    id: UUID
    title: str
    updated_at: str

class ConversationMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str
    created_at: str
