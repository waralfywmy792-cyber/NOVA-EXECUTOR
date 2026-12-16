"""Chat and conversation schemas.

Backward compatibility rules for this module:

* ``ChatRequest.messages`` / ``conversation_id`` and the three original
  ``ChatResponse`` fields keep their exact meaning.
* Every new request field is optional with a default that reproduces the
  previous behaviour (19 stored context messages, memory injection on,
  client-supplied history ignored when a stored conversation is used).
* New response fields are additive and optional, so older clients that
  only read ``reply`` / ``model`` / ``conversation_id`` keep working.
"""
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

MAX_MESSAGE_CHARS = 4000
MAX_REQUEST_MESSAGES = 20
MAX_REQUEST_CHARS = 24_000
MAX_TITLE_CHARS = 120
DEFAULT_CONTEXT_MESSAGES = 19
MAX_CONTEXT_MESSAGES = 60
DEFAULT_CONTEXT_TOKEN_BUDGET = 6000
MAX_CONTEXT_TOKEN_BUDGET = 32_000
DEFAULT_MEMORY_LIMIT = 8
MAX_MEMORY_LIMIT = 20

Role = Literal["user", "assistant"]


def _clean_title(value: str | None) -> str | None:
    """Strip/collapse a conversation title; reject empty or control text."""
    if value is None:
        return None
    cleaned = " ".join(str(value).split())
    if not cleaned:
        raise ValueError("title must not be empty")
    if any(ord(char) < 32 for char in cleaned):
        raise ValueError("title must not contain control characters")
    return cleaned[:MAX_TITLE_CHARS]


class ChatMessage(BaseModel):
    role: Role
    content: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)

    @field_validator("content")
    @classmethod
    def _content_not_blank(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("content must not contain NUL bytes")
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("content must not be blank")
        return cleaned


class ChatRequest(BaseModel):
    messages: list[ChatMessage] = Field(
        min_length=1, max_length=MAX_REQUEST_MESSAGES)
    conversation_id: UUID | None = None
    # Optional title for a *new* conversation (ignored for stored ones,
    # whose title only changes through the rename endpoint).
    title: str | None = Field(default=None, max_length=MAX_TITLE_CHARS)
    # How many recent stored messages to send verbatim to the provider.
    # Older messages are folded into a local extractive summary instead
    # of being silently dropped (see ``summarize_context``).
    context_messages: int = Field(
        default=DEFAULT_CONTEXT_MESSAGES, ge=1, le=MAX_CONTEXT_MESSAGES)
    # Approximate token ceiling for the history sent to the provider.
    context_token_budget: int = Field(
        default=DEFAULT_CONTEXT_TOKEN_BUDGET,
        ge=256, le=MAX_CONTEXT_TOKEN_BUDGET)
    summarize_context: bool = True
    # Long-term memory injection into the system prompt.
    include_memory: bool = True
    memory_limit: int = Field(
        default=DEFAULT_MEMORY_LIMIT, ge=0, le=MAX_MEMORY_LIMIT)
    # Opt-in only: for a new conversation, treat ``messages`` as real
    # history (persisted as-is).  The default keeps the historical
    # behaviour where only the last user message is used, so a client
    # can never forge assistant turns into a stored conversation.
    use_client_history: bool = False

    @field_validator("title")
    @classmethod
    def _title_clean(cls, value: str | None) -> str | None:
        return _clean_title(value)

    @model_validator(mode="after")
    def _bounded_total(self) -> "ChatRequest":
        total = sum(len(message.content) for message in self.messages)
        if total > MAX_REQUEST_CHARS:
            raise ValueError(
                f"messages exceed {MAX_REQUEST_CHARS} characters in total")
        if self.use_client_history and self.conversation_id is not None:
            raise ValueError(
                "use_client_history cannot be combined with conversation_id; "
                "stored history is the source of truth")
        return self


class ChatContextInfo(BaseModel):
    """How the provider context for one reply was assembled."""

    stored_messages: int = 0          # messages available before trimming
    included_messages: int = 0        # messages sent verbatim
    summarized_messages: int = 0      # older messages folded into summary
    dropped_messages: int = 0         # older messages neither sent nor summed
    estimated_tokens: int = 0         # heuristic estimate for sent history
    token_budget: int = DEFAULT_CONTEXT_TOKEN_BUDGET
    truncated: bool = False           # a single message had to be cut
    memory_included: bool = False
    memory_chars: int = 0


class ChatResponse(BaseModel):
    reply: str
    model: str
    conversation_id: UUID
    title: str | None = None
    context: ChatContextInfo | None = None


class ConversationSummary(BaseModel):
    id: UUID
    title: str
    updated_at: str
    created_at: str | None = None
    message_count: int | None = None
    last_role: Role | None = None
    last_message_preview: str | None = None


class ConversationMessage(BaseModel):
    role: Role
    content: str
    created_at: str
    id: UUID | None = None


class ConversationCreateRequest(BaseModel):
    """Create an empty conversation, optionally with an explicit title."""

    title: str | None = Field(default=None, max_length=MAX_TITLE_CHARS)

    @field_validator("title")
    @classmethod
    def _title_clean(cls, value: str | None) -> str | None:
        return _clean_title(value)


class ConversationRenameRequest(BaseModel):
    title: str = Field(min_length=1, max_length=MAX_TITLE_CHARS)

    @field_validator("title")
    @classmethod
    def _title_clean(cls, value: str) -> str:
        cleaned = _clean_title(value)
        assert cleaned is not None  # min_length + _clean_title guarantee it
        return cleaned


class TitleSuggestionRequest(BaseModel):
    # When true, the suggested title is also saved as the new title.
    apply: bool = False
    max_length: int = Field(default=60, ge=10, le=MAX_TITLE_CHARS)


class TitleSuggestionResponse(BaseModel):
    conversation_id: UUID
    current_title: str
    suggested_title: str
    applied: bool = False
    based_on_messages: int = 0


class ConversationSearchHit(BaseModel):
    conversation_id: UUID
    title: str
    matched_in: Literal["title", "message"]
    role: Role | None = None
    snippet: str
    created_at: str | None = None
    updated_at: str


class ContextPreviewResponse(BaseModel):
    """The context window a chat call would send, without calling AI."""

    conversation_id: UUID
    title: str
    context: ChatContextInfo
    summary: str | None = None
    included: list[ConversationMessage] = Field(default_factory=list)
    memory_context: str | None = None
