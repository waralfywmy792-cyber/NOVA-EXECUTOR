"""Human-approval gate for actions that can change external state."""
from dataclasses import dataclass
from enum import StrEnum
class RiskLevel(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"
@dataclass(frozen=True)
class ApprovalDecision:
    risk: RiskLevel
    requires_human: bool
    reason: str
_HIGH_IMPACT_TERMS = ("delete", "remove account", "send payment", "purchase", "publish", "send email", "change password", "deploy", "modify permissions", "احذف", "ادفع", "اشتري", "انشر")
def assess_instruction(instruction: str) -> ApprovalDecision:
    text = instruction.casefold()
    if any(term in text for term in _HIGH_IMPACT_TERMS):
        return ApprovalDecision(RiskLevel.HIGH, True, "This request may change external state and requires explicit user approval.")
    return ApprovalDecision(RiskLevel.LOW, False, "No high-impact action was detected by the basic classifier.")


from datetime import datetime, timedelta, timezone

def new_approval_expiry() -> datetime:
    from nova_api.config import settings
    return datetime.now(timezone.utc) + timedelta(minutes=settings.approval_ttl_minutes)

def is_expired(approval, now: datetime | None = None) -> bool:
    if approval.decision != "pending" or approval.expires_at is None:
        return False
    expires = approval.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    return expires <= (now or datetime.now(timezone.utc))
