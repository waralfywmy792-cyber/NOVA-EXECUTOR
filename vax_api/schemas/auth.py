from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=12, max_length=128)
    invite_code: str | None = Field(default=None, min_length=20, max_length=200)

    @field_validator("email", mode="before")
    @classmethod
    def _canonical_email(cls, value):
        # Accounts are stored case-folded; canonicalise at the edge so a
        # mixed-case registration can never create a shadow duplicate.
        return value.strip().casefold() if isinstance(value, str) else value

class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email", mode="before")
    @classmethod
    def _canonical_email(cls, value):
        return value.strip().casefold() if isinstance(value, str) else value

class AuthResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user_id: str
    email: EmailStr


class PasswordCheckRequest(BaseModel):
    """Candidate password for a strength check; never stored or logged."""

    password: str = Field(min_length=1, max_length=256)
    email: EmailStr | None = None


class PasswordIssue(BaseModel):
    code: str
    message_en: str
    message_ar: str


class PasswordCheckResponse(BaseModel):
    valid: bool
    score: int = Field(ge=0, le=100)
    strength: str
    entropy_bits: float
    length: int
    character_classes: dict[str, bool]
    checks: dict[str, bool]
    issues: list[PasswordIssue]


class PasswordPolicyResponse(BaseModel):
    min_length: int
    max_length: int
    min_character_classes: int
    character_classes: list[str]
    min_score: int
    blocked: list[str]
    tip_en: str
    tip_ar: str


class SessionRisk(BaseModel):
    score: int = Field(ge=0, le=100)
    level: str
    active: bool
    age_hours: float
    idle_hours: float
    expires_in_hours: float
    reasons: list[PasswordIssue]


class SecurityRecommendation(BaseModel):
    code: str
    message_en: str
    message_ar: str


# ---------------------------------------------------------------------------
# Account, session and recovery wire shapes shared by routes and clients.
# These models deliberately carry metadata only: no password, raw token,
# token hash, IP address or user-agent string ever belongs in a response.
# ---------------------------------------------------------------------------


class AccountTokenPurpose(StrEnum):
    PASSWORD_RESET = "password_reset"
    EMAIL_VERIFY = "email_verify"


class EmailDeliveryStatus(StrEnum):
    SENT = "sent"
    QUEUED = "queued"
    NOT_CONFIGURED = "not_configured"
    FAILED = "failed"
    THROTTLED = "throttled"


class SessionState(StrEnum):
    ACTIVE = "active"
    REVOKED = "revoked"
    EXPIRED = "expired"
    CURRENT = "current"


SESSION_STATE_LABELS = {
    SessionState.ACTIVE: ("Active", "نشطة"),
    SessionState.REVOKED: ("Revoked", "ملغاة"),
    SessionState.EXPIRED: ("Expired", "منتهية"),
    SessionState.CURRENT: ("This device", "الجهاز ده"),
}

DELIVERY_LABELS = {
    EmailDeliveryStatus.SENT: ("Sent", "اتبعتت"),
    EmailDeliveryStatus.QUEUED: ("Queued", "في الانتظار"),
    EmailDeliveryStatus.NOT_CONFIGURED: (
        "Email is not configured on this server",
        "البريد مش مهيأ على السيرفر ده"),
    EmailDeliveryStatus.FAILED: ("Delivery failed", "فشل الإرسال"),
    EmailDeliveryStatus.THROTTLED: (
        "Too many requests; try again later",
        "طلبات كتير؛ جرّب بعد شوية"),
}


def session_state_label(state, *, arabic: bool = False) -> str:
    """Human label for a session state; unknown values pass through."""
    try:
        key = SessionState(str(getattr(state, "value", state)).lower())
    except ValueError:
        return str(state or "")
    return SESSION_STATE_LABELS[key][1 if arabic else 0]


def delivery_status_label(status, *, arabic: bool = False) -> str:
    """Honest delivery wording, including the not-configured case."""
    try:
        key = EmailDeliveryStatus(
            str(getattr(status, "value", status)).lower())
    except ValueError:
        return str(status or "")
    return DELIVERY_LABELS[key][1 if arabic else 0]


def security_score_band(score) -> str:
    """Band a 0-100 account posture score for badges and summaries."""
    try:
        value = max(0, min(100, int(score)))
    except (TypeError, ValueError):
        return "unknown"
    if value >= 85:
        return "strong"
    if value >= 65:
        return "good"
    if value >= 40:
        return "watch"
    return "attention"


def derive_session_state(*, revoked: bool, active: bool,
                         current: bool = False) -> SessionState:
    """One state per session; the current device wins over plain active."""
    if revoked:
        return SessionState.REVOKED
    if not active:
        return SessionState.EXPIRED
    return SessionState.CURRENT if current else SessionState.ACTIVE


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=12, max_length=128)

    @model_validator(mode="after")
    def _must_change(self):
        if self.current_password == self.new_password:
            raise ValueError("new password must differ from the current one")
        return self


class PasswordResetRequestBody(BaseModel):
    email: EmailStr

    @field_validator("email", mode="before")
    @classmethod
    def _canonical_email(cls, value):
        return value.strip().casefold() if isinstance(value, str) else value


class PasswordResetConfirmBody(BaseModel):
    token: str = Field(min_length=16, max_length=256)
    new_password: str = Field(min_length=12, max_length=128)

    @field_validator("token", mode="before")
    @classmethod
    def _strip_token(cls, value):
        # Links copied from mail clients often gain surrounding spaces.
        return value.strip() if isinstance(value, str) else value


class EmailVerifyConfirmBody(BaseModel):
    token: str = Field(min_length=16, max_length=256)

    @field_validator("token", mode="before")
    @classmethod
    def _strip_token(cls, value):
        return value.strip() if isinstance(value, str) else value


class AccountTokenAcceptedResponse(BaseModel):
    """Generic 202 body: identical whether or not the account exists."""

    message: str
    email_delivery: EmailDeliveryStatus
    purpose: AccountTokenPurpose | None = None


class SessionSummary(BaseModel):
    id: UUID
    device: str = Field(max_length=120)
    created_at: datetime
    expires_at: datetime
    last_seen_at: datetime
    revoked: bool = False
    active: bool = False
    current: bool = False
    state: SessionState = SessionState.ACTIVE
    risk: SessionRisk | None = None

    @model_validator(mode="after")
    def _derive_state(self):
        self.state = derive_session_state(
            revoked=self.revoked, active=self.active, current=self.current)
        return self


class SessionListSummary(BaseModel):
    total: int = Field(default=0, ge=0)
    active: int = Field(default=0, ge=0)
    devices: int = Field(default=0, ge=0)
    high_risk: int = Field(default=0, ge=0)
    medium_risk: int = Field(default=0, ge=0)


class SessionListResponse(BaseModel):
    sessions: list[SessionSummary] = Field(default_factory=list)
    email_verified: bool = False
    summary: SessionListSummary = Field(default_factory=SessionListSummary)


class TokenInfoResponse(BaseModel):
    """Fingerprint prefix and timing only; never the token itself."""

    fingerprint_prefix: str = Field(min_length=8, max_length=16)
    session_ref: str | None = Field(default=None, max_length=16)
    issued_at: datetime
    expires_at: datetime
    expires_in_seconds: int = Field(ge=0)
    token_version: int = Field(ge=0)


class AccountProfileResponse(BaseModel):
    user_id: UUID
    email: EmailStr
    email_masked: str
    email_verified: bool = False
    email_verified_at: datetime | None = None
    is_active: bool = True
    created_at: datetime | None = None
    account_age_days: int = Field(default=0, ge=0)
    active_sessions: int = Field(default=0, ge=0)
    total_sessions: int = Field(default=0, ge=0)


class RevokeStaleSessionsRequest(BaseModel):
    idle_days: int = Field(default=30, ge=1, le=365)
    keep_current: bool = True


class RevokeSessionsResponse(BaseModel):
    revoked: int = Field(ge=0)
    current_session_kept: bool = True
    idle_days: int | None = Field(default=None, ge=1)


class PasswordBatchCheckRequest(BaseModel):
    """Score several candidates at once; none is stored or echoed."""

    passwords: list[str] = Field(min_length=1, max_length=10)
    email: EmailStr | None = None

    @field_validator("passwords")
    @classmethod
    def _bounded_candidates(cls, value: list[str]) -> list[str]:
        for candidate in value:
            if not isinstance(candidate, str) or not candidate:
                raise ValueError("each password candidate must be non-empty")
            if len(candidate) > 256:
                raise ValueError("each password candidate is too long")
        return value


class PasswordBatchCheckResponse(BaseModel):
    results: list[PasswordCheckResponse] = Field(default_factory=list)
    valid_count: int = Field(default=0, ge=0)
    strongest_index: int | None = Field(default=None, ge=0)


def summarise_password_batch(results: list[dict]) -> dict:
    """Counts and the strongest candidate index, without the candidates."""
    valid = [index for index, row in enumerate(results) if row.get("valid")]
    strongest = None
    if results:
        strongest = max(range(len(results)),
                        key=lambda index: results[index].get("score", 0))
    return {"valid_count": len(valid), "strongest_index": strongest}
