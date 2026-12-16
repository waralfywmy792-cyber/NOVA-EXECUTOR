"""NOVA Stealth: privacy redaction for text, logs, and reports.

Detects and masks secrets and personal data in Arabic and English text
before anything is shown, logged, or exported.  The engine never stores
the values it finds: findings carry only the category, a safe partial
mask, and a salted fingerprint so the owner can verify a value later
without the value itself ever being kept or returned.
"""
from __future__ import annotations

import hashlib
import hmac
import re
from dataclasses import dataclass, field

# --------------------------------------------------------------------------
# Policy
# --------------------------------------------------------------------------

CATEGORIES = (
    "api_key", "password", "token", "email", "phone", "card",
    "iban", "national_id", "ip_address", "url_secret", "private_key",
)

DEFAULT_POLICY = {
    "enabled": True,
    "categories": {name: True for name in CATEGORIES},
    "mask_style": "partial",          # partial | full | fingerprint
    "keep_last": 4,
    "redact_logs": True,
    "redact_reports": True,
    "redact_exports": True,
    "custom_terms": [],               # owner-supplied words to always hide
}

MASK_STYLES = ("partial", "full", "fingerprint")


class StealthPolicyError(ValueError):
    """Raised when a privacy policy document is invalid."""


def validate_policy(raw: dict | None) -> dict:
    """Merge a user policy over the defaults, rejecting bad values."""
    policy = {
        "enabled": DEFAULT_POLICY["enabled"],
        "categories": dict(DEFAULT_POLICY["categories"]),
        "mask_style": DEFAULT_POLICY["mask_style"],
        "keep_last": DEFAULT_POLICY["keep_last"],
        "redact_logs": True,
        "redact_reports": True,
        "redact_exports": True,
        "custom_terms": [],
    }
    if raw is None:
        return policy
    if not isinstance(raw, dict):
        raise StealthPolicyError("policy must be an object")
    for key in ("enabled", "redact_logs", "redact_reports", "redact_exports"):
        if key in raw:
            if not isinstance(raw[key], bool):
                raise StealthPolicyError(f"{key} must be true or false")
            policy[key] = raw[key]
    if "mask_style" in raw:
        if raw["mask_style"] not in MASK_STYLES:
            raise StealthPolicyError(
                "mask_style must be partial, full, or fingerprint")
        policy["mask_style"] = raw["mask_style"]
    if "keep_last" in raw:
        value = raw["keep_last"]
        if not isinstance(value, int) or isinstance(value, bool) \
                or not 0 <= value <= 6:
            raise StealthPolicyError("keep_last must be between 0 and 6")
        policy["keep_last"] = value
    if "categories" in raw:
        cats = raw["categories"]
        if not isinstance(cats, dict):
            raise StealthPolicyError("categories must be an object")
        for name, flag in cats.items():
            if name not in CATEGORIES:
                raise StealthPolicyError(f"unknown category: {name}")
            if not isinstance(flag, bool):
                raise StealthPolicyError(f"category {name} must be true/false")
            policy["categories"][name] = flag
    if "custom_terms" in raw:
        terms = raw["custom_terms"]
        if not isinstance(terms, list) or len(terms) > 50:
            raise StealthPolicyError("custom_terms must be a list of <=50")
        cleaned = []
        for term in terms:
            if not isinstance(term, str) or not 2 <= len(term.strip()) <= 80:
                raise StealthPolicyError("each custom term is 2-80 chars")
            cleaned.append(term.strip())
        policy["custom_terms"] = cleaned
    unknown = set(raw) - set(policy)
    if unknown:
        raise StealthPolicyError(f"unknown policy keys: {sorted(unknown)}")
    return policy


def policy_schema() -> dict:
    return {
        "categories": list(CATEGORIES),
        "mask_styles": list(MASK_STYLES),
        "keep_last_range": [0, 6],
        "custom_terms_max": 50,
        "defaults": validate_policy(None),
    }


# --------------------------------------------------------------------------
# Fingerprints and masks
# --------------------------------------------------------------------------

def fingerprint(value: str, salt: str = "nova-stealth") -> str:
    """Salted HMAC fingerprint: verifiable, never reversible to the value."""
    digest = hmac.new(salt.encode(), value.encode(),
                      hashlib.sha256).hexdigest()
    return "fp_" + digest[:16]


def verify_fingerprint(value: str, expected: str,
                       salt: str = "nova-stealth") -> bool:
    return hmac.compare_digest(fingerprint(value, salt), expected)


def partial_mask(value: str, keep_last: int = 4) -> str:
    compact = value.strip()
    if keep_last <= 0 or len(compact) <= keep_last + 2:
        return "•••"
    return "•••" + compact[-keep_last:]


def mask_value(value: str, category: str, policy: dict) -> str:
    style = policy.get("mask_style", "partial")
    if style == "full":
        return f"[{category}:hidden]"
    if style == "fingerprint":
        return f"[{category}:{fingerprint(value)}]"
    if category == "email" and "@" in value:
        local, _, domain = value.partition("@")
        head = local[:1] if local else ""
        return f"{head}•••@{domain}"
    return f"[{category}:{partial_mask(value, policy.get('keep_last', 4))}]"


# --------------------------------------------------------------------------
# Detection patterns (Arabic + English)
# --------------------------------------------------------------------------

_AR = "؀-ۿ"
_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("private_key", re.compile(
        r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"
        r"[\s\S]*?-----END (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("api_key", re.compile(
        r"\b(?:sk|pk|rk|api|key)[-_][A-Za-z0-9_\-]{16,}\b"
        r"|\bsk-[A-Za-z0-9]{20,}\b"
        r"|\bghp_[A-Za-z0-9]{20,}\b"
        r"|\bgithub_pat_[A-Za-z0-9_]{20,}\b"
        r"|\bAKIA[A-Z0-9]{16}\b"
        r"|\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("token", re.compile(
        r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"
        r"\.[A-Za-z0-9_\-]{5,}\b"
        r"|\bBearer\s+[A-Za-z0-9._\-]{16,}\b")),
    ("url_secret", re.compile(
        r"[?&](?:token|key|secret|password|api_key|access_token)="
        r"([^\s&#]+)", re.IGNORECASE)),
    ("password", re.compile(
        r"[\"']?(?:password|passwd|pwd|secret|api_key|apikey|"
        r"access_token|auth_token|كلمة\s*(?:السر|المرور)|باسورد|"
        r"الرقم\s*السري)[\"']?\s*[:=：]\s*[\"']?"
        r"([^\s\"',}\]]+)", re.IGNORECASE)),
    ("email", re.compile(
        r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")),
    ("iban", re.compile(r"\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]{4}){3,7}\b")),
    ("card", re.compile(r"\b(?:\d[ -]?){13,19}\b")),
    ("phone", re.compile(
        r"(?:\+\d{1,3}[ -]?)?(?:\(?\d{2,4}\)?[ -]?){2,4}\d{3,4}\b")),
    ("national_id", re.compile(r"\b\d{14}\b")),
    ("ip_address", re.compile(
        r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}"
        r"(?:25[0-5]|2[0-4]\d|1?\d?\d)\b")),
]

_LABELS_AR = {
    "api_key": "مفتاح API", "password": "كلمة سر", "token": "توكن",
    "email": "بريد إلكتروني", "phone": "رقم هاتف", "card": "بطاقة",
    "iban": "آيبان", "national_id": "رقم قومي", "ip_address": "عنوان IP",
    "url_secret": "سر داخل رابط", "private_key": "مفتاح خاص",
    "custom": "مصطلح محمي",
}


def _luhn_ok(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d = d * 2 - 9 if d * 2 > 9 else d * 2
        total += d
        alt = not alt
    return total % 10 == 0


def _valid(category: str, value: str) -> bool:
    """Reject look-alikes so ordinary numbers stay readable."""
    digits = re.sub(r"\D", "", value)
    if category == "card":
        return 13 <= len(digits) <= 19 and _luhn_ok(digits)
    if category == "phone":
        return 9 <= len(digits) <= 15
    if category == "iban":
        compact = value.replace(" ", "")
        return 15 <= len(compact) <= 34
    return True


@dataclass
class Finding:
    category: str
    label_ar: str
    masked: str
    fingerprint: str
    start: int
    end: int

    def public(self) -> dict:
        return {
            "category": self.category,
            "label_ar": self.label_ar,
            "masked": self.masked,
            "fingerprint": self.fingerprint,
        }


@dataclass
class RedactionResult:
    text: str
    findings: list[Finding] = field(default_factory=list)

    def public(self) -> dict:
        counts: dict[str, int] = {}
        for item in self.findings:
            counts[item.category] = counts.get(item.category, 0) + 1
        return {
            "text": self.text,
            "findings": [item.public() for item in self.findings],
            "counts": counts,
            "total": len(self.findings),
            "clean": not self.findings,
        }


def scan(text: str, policy: dict | None = None) -> list[Finding]:
    """Find sensitive spans.  Findings never carry the raw value."""
    policy = validate_policy(policy)
    if not policy["enabled"] or not text:
        return []
    spans: list[tuple[int, int, str, str]] = []
    for category, pattern in _PATTERNS:
        if not policy["categories"].get(category, True):
            continue
        for match in pattern.finditer(text):
            group = 1 if match.lastindex else 0
            value = match.group(group)
            if not value or not _valid(category, value):
                continue
            spans.append((match.start(group), match.end(group),
                          category, value))
    for term in policy["custom_terms"]:
        for match in re.finditer(re.escape(term), text, re.IGNORECASE):
            spans.append((match.start(), match.end(), "custom", match.group()))
    # Longest, earliest span wins; drop overlaps.
    spans.sort(key=lambda s: (s[0], -(s[1] - s[0])))
    findings: list[Finding] = []
    covered_until = -1
    for start, end, category, value in spans:
        if start < covered_until:
            continue
        covered_until = end
        findings.append(Finding(
            category=category,
            label_ar=_LABELS_AR.get(category, category),
            masked=mask_value(value, category, policy),
            fingerprint=fingerprint(value),
            start=start, end=end,
        ))
    return findings


def redact(text: str, policy: dict | None = None) -> RedactionResult:
    policy = validate_policy(policy)
    findings = scan(text, policy)
    if not findings:
        return RedactionResult(text=text, findings=[])
    pieces, cursor = [], 0
    for item in findings:
        pieces.append(text[cursor:item.start])
        pieces.append(item.masked)
        cursor = item.end
    pieces.append(text[cursor:])
    return RedactionResult(text="".join(pieces), findings=findings)


def redact_mapping(data, policy: dict | None = None, _depth: int = 0):
    """Recursively redact strings inside dicts/lists (logs, reports)."""
    policy = validate_policy(policy)
    if _depth > 8:
        return "[stealth:depth-limit]"
    if isinstance(data, str):
        return redact(data, policy).text
    if isinstance(data, dict):
        out = {}
        for key, value in data.items():
            lowered = str(key).lower()
            if any(word in lowered for word in
                   ("password", "secret", "token", "api_key", "apikey",
                    "authorization", "كلمة")):
                out[key] = "[hidden]"
            else:
                out[key] = redact_mapping(value, policy, _depth + 1)
        return out
    if isinstance(data, (list, tuple)):
        return [redact_mapping(v, policy, _depth + 1) for v in data]
    return data


def stealth_report(text: str, policy: dict | None = None) -> dict:
    """Arabic summary of what would be hidden, without the values."""
    result = redact(text, policy)
    public = result.public()
    if public["clean"]:
        summary = "النص نظيف، مفيش بيانات حساسة."
    else:
        parts = [f"{_LABELS_AR.get(k, k)}: {v}"
                 for k, v in sorted(public["counts"].items())]
        summary = "اتخفى " + "، ".join(parts) + "."
    return {**public, "summary_ar": summary}
