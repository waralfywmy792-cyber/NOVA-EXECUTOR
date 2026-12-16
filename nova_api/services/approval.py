"""Conservative approval classification for externally impactful requests."""
from dataclasses import dataclass
from enum import StrEnum
import re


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


_CRITICAL_PATTERNS = (
    r"\b(wipe|drop|destroy)\s+(the\s+)?(database|db|production)\b",
    r"\b(steal|exfiltrate)\s+(credentials|passwords|tokens|secrets)\b",
    r"\b(bypass|disable)\s+(authentication|authorization|security)\b",
    r"\bdeploy\s+(malware|ransomware)\b",
    r"(امسح|احذف|دمر)\s+(قاعدة البيانات|بيانات الإنتاج)",
    r"(اسرق|استخرج)\s+(كلمات المرور|بيانات الدخول|المفاتيح السرية)",
)
_HIGH_IMPACT_PATTERNS = (
    r"\b(delete|remove|purchase|buy|pay|transfer|send|publish|post|deploy|cancel|book|reserve)\b",
    r"\b(change|reset)\s+(password|permissions|account|billing)\b",
    r"\b(send|submit)\s+(email|message|form|application)\b",
    r"(احذف|امسح|اشتري|ادفع|حوّل|حول|انشر|أرسل|ارسل|احجز|الغِ|ألغي)",
    r"(غيّر|غير|أعد ضبط)\s*(كلمة المرور|الصلاحيات|الحساب)",
)


def _matches(instruction: str, patterns: tuple[str, ...]) -> bool:
    return any(re.search(pattern, instruction, flags=re.IGNORECASE) for pattern in patterns)


def assess_instruction(instruction: str) -> ApprovalDecision:
    normalized = " ".join(instruction.casefold().split())
    if _matches(normalized, _CRITICAL_PATTERNS):
        return ApprovalDecision(
            RiskLevel.CRITICAL,
            True,
            "This request may cause severe or irreversible harm and must not run automatically.",
        )
    if _matches(normalized, _HIGH_IMPACT_PATTERNS):
        return ApprovalDecision(
            RiskLevel.HIGH,
            True,
            "This request may change external state and requires explicit user approval.",
        )
    return ApprovalDecision(
        RiskLevel.LOW,
        False,
        "No high-impact action was detected; this classifier is not a complete security boundary.",
    )
