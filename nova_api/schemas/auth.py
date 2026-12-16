from pydantic import BaseModel, EmailStr, Field


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=12, max_length=128)

class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)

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
