"""Human-approval gate for actions that can change external state.

Classification is deliberately lexical and explainable: every decision
carries the terms that matched and the category they came from, so the UI
and audit log can say *why* a task needs a human instead of showing an
opaque score.  Risk bands:

* ``critical`` -- irreversible/destructive phrasing (wipe, drop table);
* ``high``     -- changes external state (pay, publish, delete, deploy);
* ``medium``   -- touches the outside world but is ordinarily reversible
  (upload, send a message); recorded, but no human gate;
* ``low``      -- nothing detected.

Only high/critical require explicit human approval.  Negated phrasing
("do not delete ...", "لا تحذف") does not raise the band on its own.
"""
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import StrEnum

from nova_api.services.policy import normalize_instruction


class RiskLevel(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


_RISK_RANK = {level: rank for rank, level in enumerate(RiskLevel)}


def risk_rank(level) -> int:
    """Numeric rank of a risk level; unknown levels rank as low."""
    try:
        return _RISK_RANK[RiskLevel(str(level).strip().lower())]
    except (ValueError, KeyError):
        return 0


@dataclass(frozen=True)
class ApprovalDecision:
    risk: RiskLevel
    requires_human: bool
    reason: str
    matched_terms: tuple[str, ...] = field(default_factory=tuple)
    categories: tuple[str, ...] = field(default_factory=tuple)

    @property
    def score(self) -> int:
        """0-3 score mirroring the risk band, for sorting/dashboards."""
        return risk_rank(self.risk)


# category -> (risk, terms).  Terms match as substrings of the casefolded
# instruction, Arabic included, exactly as the original classifier did.
_TERM_CATEGORIES: dict[str, tuple[RiskLevel, tuple[str, ...]]] = {
    "destruction": (RiskLevel.CRITICAL, (
        "wipe database", "wipe the database", "drop table",
        "drop database", "erase everything", "destroy all",
        "امسح قاعدة البيانات", "احذف كل شيء", "دمر كل",
    )),
    "money": (RiskLevel.HIGH, (
        "send payment", "make a payment", "purchase", "buy now",
        "transfer money", "wire money", "refund",
        "ادفع", "اشتري", "حول فلوس", "حوّل فلوس", "استرجاع مبلغ",
    )),
    "deletion": (RiskLevel.HIGH, (
        "delete", "remove account", "close account", "احذف", "امسح الحساب",
    )),
    "publishing": (RiskLevel.HIGH, (
        "publish", "post publicly", "send email", "send an email",
        "انشر", "ابعت ايميل", "أرسل بريد",
    )),
    "account_security": (RiskLevel.HIGH, (
        "change password", "reset password", "modify permissions",
        "grant access", "revoke access",
        "غير كلمة السر", "غيّر كلمة السر", "عدل الصلاحيات",
    )),
    "deployment": (RiskLevel.HIGH, (
        "deploy", "release to production", "انشر على السيرفر",
    )),
    "credential_exposure": (RiskLevel.CRITICAL, (
        "send the api key", "share the password", "send my password",
        "share credentials", "leak the token", "ابعت كلمة السر",
        "شارك كلمة السر", "ابعت مفتاح",
    )),
    "account_takeover": (RiskLevel.HIGH, (
        "disable two factor", "disable 2fa", "turn off 2fa",
        "make me admin", "grant admin", "add a new admin",
        "عطل التحقق بخطوتين", "خليني ادمن",
    )),
    "external_send": (RiskLevel.MEDIUM, (
        "send a message", "send message", "upload", "share with",
        "ابعت رسالة", "ارفع ملف", "شارك مع",
    )),
    "download": (RiskLevel.MEDIUM, (
        "download", "install", "نزّل", "نزل", "ثبّت", "ثبت",
    )),
}

# Backwards-compatible flat view of the high-impact terms.
_HIGH_IMPACT_TERMS = tuple(
    term for _risk, terms in _TERM_CATEGORIES.values()
    if _risk in (RiskLevel.HIGH, RiskLevel.CRITICAL) for term in terms
)

_NEGATIONS = ("do not", "don't", "dont", "never", "without",
              "لا ", "مت", "ما ", "بدون", "من غير")


def _is_negated(text: str, term: str) -> bool:
    """True when every occurrence of ``term`` is directly negated."""
    start = 0
    seen = False
    while True:
        pos = text.find(term, start)
        if pos < 0:
            return seen
        seen = True
        window = text[max(0, pos - 24):pos]
        if not any(neg in window for neg in _NEGATIONS):
            return False
        start = pos + len(term)


def assess_instruction(instruction: str) -> ApprovalDecision:
    # Match on the folded form so zero-width characters, Arabic vowel
    # marks, spaced-out letters or leetspeak cannot slip a high-impact
    # phrase past the human gate.
    text = normalize_instruction(instruction or "")
    matched: list[str] = []
    categories: list[str] = []
    risk = RiskLevel.LOW
    for category, (band, terms) in _TERM_CATEGORIES.items():
        hits = [term for term in terms
                if term in text and not _is_negated(text, term)]
        if not hits:
            continue
        matched.extend(hits)
        categories.append(category)
        if risk_rank(band) > risk_rank(risk):
            risk = band
    if risk in (RiskLevel.HIGH, RiskLevel.CRITICAL):
        return ApprovalDecision(
            risk, True,
            "This request may change external state and requires "
            "explicit user approval.",
            tuple(matched), tuple(categories))
    if risk is RiskLevel.MEDIUM:
        return ApprovalDecision(
            risk, False,
            "This request touches external systems but is ordinarily "
            "reversible, so no approval gate was applied.",
            tuple(matched), tuple(categories))
    return ApprovalDecision(
        RiskLevel.LOW, False,
        "No high-impact action was detected by the basic classifier.")


def assess_instruction_detailed(instruction: str) -> dict:
    """JSON-ready view of :func:`assess_instruction` for APIs/audit."""
    decision = assess_instruction(instruction)
    return {
        "risk": decision.risk.value,
        "score": decision.score,
        "requires_human": decision.requires_human,
        "reason": decision.reason,
        "matched_terms": list(decision.matched_terms),
        "categories": list(decision.categories),
    }


def new_approval_expiry(now: datetime | None = None) -> datetime:
    from nova_api.config import settings
    base = now or datetime.now(timezone.utc)
    if base.tzinfo is None:
        base = base.replace(tzinfo=timezone.utc)
    return base + timedelta(minutes=settings.approval_ttl_minutes)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def is_expired(approval, now: datetime | None = None) -> bool:
    if approval.decision != "pending" or approval.expires_at is None:
        return False
    return _aware(approval.expires_at) <= (now or datetime.now(timezone.utc))


def approval_seconds_left(approval, now: datetime | None = None) -> int | None:
    """Seconds until a pending approval expires (negative if past)."""
    expires = _aware(getattr(approval, "expires_at", None))
    if expires is None:
        return None
    return int((expires - (now or datetime.now(timezone.utc))).total_seconds())


# An approval this close to expiry is worth surfacing in the UI.
EXPIRING_SOON_SECONDS = 15 * 60


def expiry_state(approval, now: datetime | None = None) -> str:
    """``decided`` / ``no_expiry`` / ``expired`` / ``expiring_soon`` / ``open``."""
    if getattr(approval, "decision", "pending") != "pending":
        return "decided"
    left = approval_seconds_left(approval, now)
    if left is None:
        return "no_expiry"
    if left <= 0:
        return "expired"
    if left <= EXPIRING_SOON_SECONDS:
        return "expiring_soon"
    return "open"


def can_decide(approval, now: datetime | None = None) -> bool:
    return expiry_state(approval, now) in {"open", "expiring_soon", "no_expiry"}


def can_execute(approval, now: datetime | None = None) -> bool:
    """An approved, unexecuted tool approval still inside its window."""
    if getattr(approval, "decision", None) != "approved":
        return False
    if getattr(approval, "executed_at", None) is not None:
        return False
    left = approval_seconds_left(approval, now)
    return left is None or left > 0


def tool_args_fingerprint(tool_name: str | None, tool_args) -> str:
    """Stable fingerprint binding an approval to its exact tool call.

    Canonical JSON (sorted keys, tight separators) over the tool name
    and arguments, hashed. Recorded in audit details at decide and
    execute time, so any later edit to the stored arguments is visible
    as a fingerprint change instead of silently changing what the
    human approved.
    """
    import hashlib
    import json

    canonical = json.dumps(
        {"tool": tool_name or "", "args": tool_args or {}},
        sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def clean_decision_reason(reason: str | None) -> str:
    """A decision reason safe for audit rows and API responses.

    Control characters and whitespace runs are folded, length is
    capped, and credential-shaped substrings are masked: a reason like
    "used key sk-..." must not copy the key into the audit log.
    """
    from nova_api.services.policy import redact_secret_text

    text = "".join(char if ord(char) >= 32 and ord(char) != 127 else " "
                   for char in (reason or ""))
    text = " ".join(text.split())[:500]
    return redact_secret_text(text)


def decision_guard(approval, decision: str,
                   now: datetime | None = None) -> dict:
    """Whether ``decision`` may be recorded on this approval right now.

    One pure source for the route's status codes: an expired approval
    is 410 (gone, ask again), an already-decided one is 409 (conflict
    with the recorded human decision), anything else may proceed.
    """
    if decision not in {"approved", "rejected"}:
        return {"allowed": False, "status_code": 422,
                "message": "Decision must be approved or rejected."}
    state = expiry_state(approval, now)
    if getattr(approval, "decision", None) == "expired" or \
            state == "expired":
        return {"allowed": False, "status_code": 410,
                "message": "This approval has expired."}
    if getattr(approval, "decision", None) != "pending":
        return {"allowed": False, "status_code": 409,
                "message": "This approval has already been decided."}
    return {"allowed": True, "status_code": 200, "message": "ok"}


def summarize_approvals(approvals, now: datetime | None = None) -> dict:
    """Counts by decision/kind plus expiry pressure, for dashboards."""
    rows = list(approvals)
    by_decision: dict[str, int] = {}
    by_kind: dict[str, int] = {}
    expiring_soon = expired_pending = executed = 0
    next_expiry = None
    decision_seconds: list[float] = []
    for row in rows:
        by_decision[row.decision] = by_decision.get(row.decision, 0) + 1
        kind = getattr(row, "kind", None) or "task"
        by_kind[kind] = by_kind.get(kind, 0) + 1
        state = expiry_state(row, now)
        if state == "expiring_soon":
            expiring_soon += 1
        elif state == "expired":
            expired_pending += 1
        if getattr(row, "executed_at", None) is not None:
            executed += 1
        if row.decision == "pending" and row.expires_at is not None:
            expires = _aware(row.expires_at)
            if next_expiry is None or expires < next_expiry:
                next_expiry = expires
        decided_at = _aware(getattr(row, "decided_at", None))
        created_at = _aware(getattr(row, "created_at", None))
        if decided_at is not None and created_at is not None and \
                row.decision in {"approved", "rejected"}:
            decision_seconds.append(
                max(0.0, (decided_at - created_at).total_seconds()))
    decided = sum(count for name, count in by_decision.items()
                  if name in {"approved", "rejected"})
    return {
        "total": len(rows),
        "by_decision": by_decision,
        "by_kind": by_kind,
        "pending": by_decision.get("pending", 0),
        "approved": by_decision.get("approved", 0),
        "rejected": by_decision.get("rejected", 0),
        "expired": by_decision.get("expired", 0),
        "expired_pending": expired_pending,
        "expiring_soon": expiring_soon,
        "executed": executed,
        "approval_rate": round(
            by_decision.get("approved", 0) / decided, 4) if decided else 0.0,
        "next_expiry_at": next_expiry.isoformat() if next_expiry else None,
        # How long humans actually take to decide; a queue nobody
        # answers shows up here before approvals start expiring.
        "avg_decision_seconds": round(
            sum(decision_seconds) / len(decision_seconds), 1)
        if decision_seconds else None,
        "slowest_decision_seconds": round(max(decision_seconds), 1)
        if decision_seconds else None,
    }


import ast
import base64
import binascii
import csv
import hashlib
import io
import json
import math
import operator
import re
import secrets
import statistics
import string
import unicodedata
import uuid
from collections import Counter
from datetime import UTC, datetime
from urllib.parse import quote, unquote

from nova_api.services.llm import _split_sentence_text
from nova_api.services.policy import (
    MAX_JSON_CHARS,
    ToolError,
    _boolean,
    _choice,
    _clean,
    _date_arg,
    _integer,
    _json_value,
    _number,
    _numbers,
    _text,
)

# --------------------------------------------------------------------------
# Basic registry tools, including the approval-gated HTTP and browser tools.
# Handlers are pure functions over bounded, validated input; the
# registry in nova_api.services.tools wires them to permissions.
# --------------------------------------------------------------------------


_OPS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod, ast.Pow: operator.pow,
    ast.USub: operator.neg, ast.UAdd: operator.pos,
}


def _calc(args: dict) -> dict:
    expr = _text(args, "expression", max_chars=200, strip=True)
    try:
        tree = ast.parse(expr, mode="eval")
    except (SyntaxError, RecursionError, MemoryError) as exc:
        raise ToolError("invalid arithmetic expression") from exc
    nodes = list(ast.walk(tree))
    if len(nodes) > 100:
        raise ToolError("expression is too complex")

    def ev(node, depth=0):
        if depth > 30:
            raise ToolError("expression is nested too deeply")
        if isinstance(node, ast.Expression):
            return ev(node.body, depth + 1)
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
                raise ToolError("only numbers are allowed")
            if not math.isfinite(node.value) or abs(node.value) > 1e15:
                raise ToolError("number out of range")
            return node.value
        if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
            left, right = ev(node.left, depth + 1), ev(node.right, depth + 1)
            if isinstance(node.op, ast.Pow):
                if abs(right) > 64:
                    raise ToolError("exponent too large")
                if left and right > 0 and right * math.log10(abs(left)) > 100:
                    raise ToolError("result too large")
            if isinstance(node.op, (ast.Div, ast.FloorDiv, ast.Mod)) and right == 0:
                raise ToolError("division by zero")
            result = _OPS[type(node.op)](left, right)
            if isinstance(result, complex) or not math.isfinite(result) \
                    or abs(result) > 1e100:
                raise ToolError("result out of range")
            return result
        if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
            return _OPS[type(node.op)](ev(node.operand, depth + 1))
        raise ToolError("only arithmetic is allowed")

    try:
        return {"result": ev(tree)}
    except ToolError:
        raise
    except Exception as exc:
        raise ToolError("invalid arithmetic expression") from exc


def _text_stats(args: dict) -> dict:
    text = _text(args, allow_empty=True)
    words = re.findall(r"[^\W_]+", text, flags=re.UNICODE)
    return {
        "characters": len(text),
        "characters_without_spaces": len(re.sub(r"\s", "", text)),
        "words": len(words),
        "unique_words": len({word.lower() for word in words}),
        "lines": text.count("\n") + 1 if text else 0,
        "paragraphs": len([p for p in re.split(r"\n\s*\n", text) if p.strip()]),
        "sentences": len(_split_sentence_text(text)) if text.strip() else 0,
    }


def _json_validate(args: dict) -> dict:
    value = _json_value(args)
    result = {"valid": True, "type": type(value).__name__}
    if isinstance(value, (dict, list, str)):
        result["length"] = len(value)
    return result


def _sha256(args: dict) -> dict:
    text = _text(args, allow_empty=True)
    return {"sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()}


def _utc_now(args: dict) -> dict:
    now = datetime.now(UTC)
    return {"utc": now.isoformat(), "epoch_seconds": int(now.timestamp())}


def _echo(args: dict) -> dict:
    return {"text": _text(args, max_chars=2_000, allow_empty=True)}


def _slugify(args: dict) -> dict:
    raw = _text(args, max_chars=500)
    allow_unicode = _boolean(args, "allow_unicode", False)
    if allow_unicode:
        text = unicodedata.normalize("NFC", raw).lower()
        slug = re.sub(r"[^\w]+", "-", text, flags=re.UNICODE)
    else:
        text = unicodedata.normalize("NFKD", raw)
        text = text.encode("ascii", "ignore").decode().lower()
        slug = re.sub(r"[^a-z0-9]+", "-", text)
    return {"slug": slug.strip("-")[:120]}


def _word_frequency(args: dict) -> dict:
    text = _text(args)
    top_n = _integer(args, "top_n", default=20, minimum=1, maximum=100)
    min_length = _integer(args, "min_length", default=1, minimum=1, maximum=30)
    words = [word for word in
             re.findall(r"[^\W_]+", text.lower(), flags=re.UNICODE)
             if len(word) >= min_length]
    top = Counter(words).most_common(top_n)
    return {"total_words": len(words), "unique_words": len(set(words)),
            "top": [{"word": w, "count": c} for w, c in top]}


def _extract_links(args: dict) -> dict:
    text = _text(args)
    urls = [url.rstrip(".,;:!?؟)]}>\"'") for url in
            re.findall(r"https?://[^\s<>\"']+", text)]
    emails = re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", text)
    return {"urls": list(dict.fromkeys(urls))[:50],
            "emails": list(dict.fromkeys(emails))[:50]}


def _base64_encode(args: dict) -> dict:
    raw = _text(args, max_chars=10_000, allow_empty=True).encode("utf-8")
    return {"base64": base64.b64encode(raw).decode("ascii")}


def _base64_decode(args: dict) -> dict:
    encoded = _text(args, "base64", max_chars=20_000, allow_empty=True).strip()
    try:
        raw = base64.b64decode(encoded, validate=True)
        if len(raw) > 10_000:
            raise ToolError("decoded text too large")
        return {"text": raw.decode("utf-8")}
    except ToolError:
        raise
    except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
        raise ToolError("invalid base64") from exc


def _url_encode(args: dict) -> dict:
    return {"encoded": quote(_text(args, allow_empty=True), safe="")}


def _url_decode(args: dict) -> dict:
    text = _text(args, allow_empty=True)
    return {"decoded": unquote(text),
            "valid_percent_encoding": not re.search(r"%(?![0-9A-Fa-f]{2})", text)}


def _temperature(args: dict) -> dict:
    value = _number(args, "value", minimum=-1e6, maximum=1e6)
    unit = _choice(args, "from", {"c", "f", "k"}, default="c")
    celsius = {"c": value, "f": (value - 32) * 5 / 9, "k": value - 273.15}[unit]
    if celsius < -273.15:
        raise ToolError("temperature is below absolute zero")
    return {"celsius": _clean(celsius),
            "fahrenheit": _clean(celsius * 9 / 5 + 32),
            "kelvin": _clean(celsius + 273.15)}


_LENGTH = {"mm": 0.001, "cm": 0.01, "m": 1.0, "km": 1000.0,
           "in": 0.0254, "ft": 0.3048, "yd": 0.9144, "mi": 1609.344,
           "nmi": 1852.0}


def _convert(args: dict, table: dict, *, nonnegative: bool = True) -> dict:
    value = _number(args, "value", minimum=0 if nonnegative else -1e15,
                    maximum=1e15)
    source = _choice(args, "from", set(table))
    target = _choice(args, "to", set(table))
    base = value * table[source]
    return {"result": _clean(base / table[target]), "value": value,
            "from": source, "to": target}


def _length_convert(args: dict) -> dict:
    return _convert(args, _LENGTH, nonnegative=False)


def _date_add(args: dict) -> dict:
    start = _date_arg(args)
    days = _integer(args, "days", default=0, minimum=-36_500, maximum=36_500)
    try:
        return {"date": (start + timedelta(days=days)).isoformat()}
    except OverflowError as exc:
        raise ToolError("resulting date is out of range") from exc


def _days_between(args: dict) -> dict:
    start, end = _date_arg(args, "start"), _date_arg(args, "end")
    return {"days": (end - start).days}


def _read_csv(raw: str, delimiter: str | None = None):
    if delimiter is not None and (len(delimiter) != 1 or delimiter in "\r\n\""):
        raise ToolError("delimiter must be a single character")
    if delimiter is None:
        sample = raw[:2_000]
        try:
            delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
        except csv.Error:
            delimiter = ","
    reader = csv.DictReader(io.StringIO(raw), delimiter=delimiter)
    if not reader.fieldnames or any(not (name or "").strip()
                                     for name in reader.fieldnames):
        raise ToolError("csv needs a header row with non-empty column names")
    if len(reader.fieldnames) > 100:
        raise ToolError("csv has too many columns (max 100)")
    if len(set(reader.fieldnames)) != len(reader.fieldnames):
        raise ToolError("csv column names must be unique")
    rows = []
    for row in reader:
        if None in row:
            raise ToolError("csv row has more fields than the header")
        rows.append({key: (value if value is not None else "")
                     for key, value in row.items()})
        if len(rows) > 1_000:
            raise ToolError("csv has too many rows (max 1000)")
    return reader.fieldnames, rows, delimiter


def _csv_to_json(args: dict) -> dict:
    raw = _text(args, "csv", max_chars=MAX_JSON_CHARS)
    delimiter = args.get("delimiter")
    if delimiter is not None and not isinstance(delimiter, str):
        raise ToolError("delimiter must be a string")
    fields, rows, used = _read_csv(raw, delimiter)
    return {"columns": fields, "rows": rows, "count": len(rows),
            "delimiter": used}


def _json_format(args: dict) -> dict:
    value = _json_value(args)
    indent = _integer(args, "indent", default=2, minimum=0, maximum=8)
    sort_keys = _boolean(args, "sort_keys", True)
    formatted = json.dumps(value, ensure_ascii=False, indent=indent,
                           sort_keys=sort_keys)
    if len(formatted) > 100_000:
        raise ToolError("formatted JSON is too large")
    return {"formatted": formatted}


def _uuid_generate(args: dict) -> dict:
    count = _integer(args, "count", default=1, minimum=1, maximum=50)
    values = [str(uuid.uuid4()) for _ in range(count)]
    return {"uuid": values[0], "uuids": values, "count": count}


def _password_strength(args: dict) -> dict:
    password = _text(args, "password", max_chars=1_024, allow_empty=True)
    checks = {
        "length_12_plus": len(password) >= 12,
        "lowercase": any(c.islower() for c in password),
        "uppercase": any(c.isupper() for c in password),
        "digit": any(c.isdigit() for c in password),
        "symbol": any(c in string.punctuation for c in password),
    }
    pool = (26 * checks["lowercase"] + 26 * checks["uppercase"]
            + 10 * checks["digit"] + len(string.punctuation) * checks["symbol"])
    entropy = round(len(password) * math.log2(pool), 1) if pool else 0.0
    score = sum(checks.values())
    label = ["very weak", "weak", "fair", "good", "strong", "excellent"][score]
    suggestions = [name for name, ok in checks.items() if not ok]
    return {"score": score, "label": label, "checks": checks,
            "length": len(password), "estimated_entropy_bits": entropy,
            "suggestions": suggestions}


def _random_token(args: dict) -> dict:
    length = _integer(args, "length", default=32, minimum=8, maximum=128)
    return {"token": secrets.token_urlsafe(length)}


def _number_stats(args: dict) -> dict:
    nums = _numbers(args)
    median = statistics.median(nums)
    result = {"count": len(nums), "sum": _clean(sum(nums)),
              "mean": _clean(statistics.fmean(nums)), "median": _clean(median),
              "min": min(nums), "max": max(nums),
              "range": _clean(max(nums) - min(nums))}
    if len(nums) >= 2:
        result["variance"] = _clean(statistics.variance(nums))
        result["stdev"] = _clean(statistics.stdev(nums))
    if len(nums) >= 4:
        q1, _, q3 = statistics.quantiles(nums, n=4, method="inclusive")
        result.update({"q1": _clean(q1), "q3": _clean(q3),
                       "iqr": _clean(q3 - q1)})
    modes = statistics.multimode(nums)
    result["modes"] = modes[:10]
    return result


def _http_get(args: dict) -> dict:
    from nova_api.services.integrations import IntegrationError, SafeHttpClient
    url = _text(args, "url", max_chars=2_048, strip=True)
    try:
        result = SafeHttpClient().get(url)
    except IntegrationError as exc:
        raise ToolError(str(exc)) from exc
    result["text"] = result["text"][:4000]
    return result


def _browser_fetch(args: dict) -> dict:
    from nova_api.services.browser import BrowserError, fetch_page
    url = _text(args, "url", max_chars=2_048, strip=True)
    try:
        return fetch_page(url)
    except BrowserError as exc:
        raise ToolError(str(exc)) from exc
