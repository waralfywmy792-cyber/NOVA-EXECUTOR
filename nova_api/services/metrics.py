"""Lightweight runtime metrics: request counts and per-user totals.

Counters live in process memory and reset on restart; database totals are
read live. Nothing here exposes another user's data or any secret.
"""
import threading
import time
from collections import Counter, deque
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from nova_api.models import (
    AgentAssignment,
    Approval,
    AuditEvent,
    ChatMessage,
    Conversation,
    MemoryEntry,
    Notification,
    Task,
    User,
)

_STARTED = time.monotonic()
_LOCK = threading.Lock()
_REQUESTS: Counter = Counter()
_ERRORS: Counter = Counter()
_LATENCY_BUCKETS_MS = (10, 50, 100, 250, 500, 1000, 2500, 5000)
_LATENCY: Counter = Counter()
_LATENCY_TOTAL_MS = 0.0
_LATENCY_COUNT = 0
_LATENCY_MIN_MS: float | None = None
_LATENCY_MAX_MS: float | None = None
_STATUS_CLASSES: Counter = Counter()
# Recent request timestamps (monotonic) for a requests/minute rate;
# bounded so a long-running process cannot grow this without limit.
_RECENT_REQUESTS: deque = deque(maxlen=2000)

def record_request(method: str, status_code: int,
                   duration_ms: float | None = None) -> None:
    global _LATENCY_TOTAL_MS, _LATENCY_COUNT
    global _LATENCY_MIN_MS, _LATENCY_MAX_MS
    with _LOCK:
        _REQUESTS[method] += 1
        _STATUS_CLASSES[f"{status_code // 100}xx"] += 1
        _RECENT_REQUESTS.append(time.monotonic())
        if status_code >= 400:
            _ERRORS[status_code] += 1
        if duration_ms is not None and duration_ms >= 0:
            _LATENCY_COUNT += 1
            _LATENCY_TOTAL_MS += duration_ms
            _LATENCY_MIN_MS = duration_ms if _LATENCY_MIN_MS is None \
                else min(_LATENCY_MIN_MS, duration_ms)
            _LATENCY_MAX_MS = duration_ms if _LATENCY_MAX_MS is None \
                else max(_LATENCY_MAX_MS, duration_ms)
            for bucket in _LATENCY_BUCKETS_MS:
                if duration_ms <= bucket:
                    _LATENCY[bucket] += 1
                    break
            else:
                _LATENCY["over"] += 1

def _percentile_bucket(percent: float):
    """Smallest latency bucket covering ``percent`` of samples."""
    threshold = percent / 100 * _LATENCY_COUNT
    cumulative = 0
    for bucket in _LATENCY_BUCKETS_MS:
        cumulative += _LATENCY.get(bucket, 0)
        if cumulative >= threshold:
            return bucket
    return "over"

def _latency_snapshot() -> dict:
    """Average and bucketed latency; caller must hold the lock."""
    if not _LATENCY_COUNT:
        return {"samples": 0, "average_ms": None, "buckets_ms": {}}
    return {
        "samples": _LATENCY_COUNT,
        "average_ms": round(_LATENCY_TOTAL_MS / _LATENCY_COUNT, 2),
        "min_ms": round(_LATENCY_MIN_MS, 2)
        if _LATENCY_MIN_MS is not None else None,
        "max_ms": round(_LATENCY_MAX_MS, 2)
        if _LATENCY_MAX_MS is not None else None,
        "p50_within_ms": _percentile_bucket(50),
        "p95_within_ms": _percentile_bucket(95),
        "p99_within_ms": _percentile_bucket(99),
        "buckets_ms": {str(k): v for k, v in sorted(
            _LATENCY.items(), key=lambda item: str(item[0]))},
    }

def runtime_snapshot() -> dict:
    with _LOCK:
        requests = dict(_REQUESTS)
        errors = {str(code): count for code, count in _ERRORS.items()}
        status_classes = {name: _STATUS_CLASSES.get(name, 0)
                          for name in ("2xx", "3xx", "4xx", "5xx")}
        latency = _latency_snapshot()
        cutoff = time.monotonic() - 60
        recent = sum(1 for stamp in _RECENT_REQUESTS if stamp >= cutoff)
    total = sum(requests.values())
    total_errors = sum(errors.values())
    return {
        "uptime_seconds": round(time.monotonic() - _STARTED, 1),
        "requests_by_method": requests,
        "total_requests": total,
        "errors_by_status": errors,
        "total_errors": total_errors,
        "error_rate_percent": round(total_errors * 100 / total, 2)
        if total else 0.0,
        "status_classes": status_classes,
        "requests_last_minute": recent,
        "latency": latency,
    }

def _count(db: Session, model, user: User) -> int:
    return db.scalar(
        select(func.count()).select_from(model).where(model.user_id == user.id)
    ) or 0

def user_totals(db: Session, user: User) -> dict:
    tasks_by_status = dict(db.execute(
        select(Task.status, func.count()).where(Task.user_id == user.id)
        .group_by(Task.status)
    ).all())
    return {
        "tasks": _count(db, Task, user),
        "tasks_by_status": tasks_by_status,
        "conversations": _count(db, Conversation, user),
        "memories": _count(db, MemoryEntry, user),
        "dispatches": _count(db, AgentAssignment, user),
        "pending_approvals": db.scalar(
            select(func.count()).select_from(Approval).where(
                Approval.user_id == user.id, Approval.decision == "pending"
            )
        ) or 0,
        "unread_notifications": db.scalar(
            select(func.count()).select_from(Notification).where(
                Notification.user_id == user.id,
                Notification.read_at.is_(None),
            )
        ) or 0,
        "audit_events": _count(db, AuditEvent, user),
    }

def user_activity(db: Session, user: User, days: int = 7) -> dict:
    """Per-day counts of the caller's own activity over a window.

    Days are UTC calendar days, oldest first, zero-filled so a chart
    can render the series directly.  Only counts leave the database.
    """
    window = max(1, min(days, 90))
    today = datetime.now(timezone.utc).date()
    start_day = today - timedelta(days=window - 1)
    since = datetime(start_day.year, start_day.month, start_day.day,
                     tzinfo=timezone.utc)
    series = {start_day + timedelta(days=offset): {
        "date": (start_day + timedelta(days=offset)).isoformat(),
        "tasks": 0, "conversations": 0, "messages": 0,
        "notifications": 0, "audit_events": 0}
        for offset in range(window)}

    def bucket(moment) -> dict | None:
        if moment is None:
            return None
        day = moment.date()
        return series.get(day)

    for model, field in ((Task, "tasks"), (Conversation, "conversations"),
                         (Notification, "notifications"),
                         (AuditEvent, "audit_events")):
        stamps = db.scalars(select(model.created_at).where(
            model.user_id == user.id, model.created_at >= since)).all()
        for stamp in stamps:
            entry = bucket(stamp)
            if entry is not None:
                entry[field] += 1
    message_stamps = db.scalars(
        select(ChatMessage.created_at)
        .join(Conversation,
              ChatMessage.conversation_id == Conversation.id)
        .where(Conversation.user_id == user.id,
               ChatMessage.created_at >= since)).all()
    for stamp in message_stamps:
        entry = bucket(stamp)
        if entry is not None:
            entry["messages"] += 1
    days_list = [series[day] for day in sorted(series)]
    return {
        "days": window,
        "series": days_list,
        "totals": {field: sum(day[field] for day in days_list)
                   for field in ("tasks", "conversations", "messages",
                                 "notifications", "audit_events")},
    }

def workspace_health(db: Session, user: User) -> dict:
    """What needs this user's attention right now, with a simple status."""
    totals = user_totals(db, user)
    by_status = totals["tasks_by_status"]
    now = datetime.now(timezone.utc)
    oldest_pending = db.scalar(
        select(func.min(Approval.created_at)).where(
            Approval.user_id == user.id,
            Approval.decision == "pending"))
    pending_age_hours = None
    if oldest_pending is not None:
        if oldest_pending.tzinfo is None:
            oldest_pending = oldest_pending.replace(tzinfo=timezone.utc)
        pending_age_hours = round(
            max(0.0, (now - oldest_pending).total_seconds() / 3600), 2)
    attention = []
    if totals["pending_approvals"]:
        attention.append("pending_approvals")
    if by_status.get("failed"):
        attention.append("failed_tasks")
    if by_status.get("awaiting_approval"):
        attention.append("tasks_awaiting_approval")
    if totals["unread_notifications"]:
        attention.append("unread_notifications")
    return {
        "status": "attention" if attention else "ok",
        "attention": attention,
        "pending_approvals": totals["pending_approvals"],
        "oldest_pending_approval_age_hours": pending_age_hours,
        "failed_tasks": by_status.get("failed", 0),
        "running_tasks": by_status.get("running", 0),
        "awaiting_approval_tasks": by_status.get("awaiting_approval", 0),
        "unread_notifications": totals["unread_notifications"],
        "totals": totals,
    }

import math
import re
import secrets
import string
from fractions import Fraction

from nova_api.services.policy import (
    _MISSING,
    ToolError,
    _boolean,
    _check_json_value,
    _choice,
    _clean,
    _integer,
    _integers,
    _list,
    _number,
    _numbers,
    _text,
)

# --------------------------------------------------------------------------
# Mathematics and finance tools (quantitative surface).
# Handlers are pure functions over bounded, validated input; the
# registry in nova_api.services.tools wires them to permissions.
# --------------------------------------------------------------------------

def _percentage(args: dict) -> dict:
    mode = _choice(args, "mode",
                   {"percent_of", "what_percent", "percent_change",
                    "increase", "decrease"})
    if mode == "percent_of":
        value = _number(args, "value", minimum=-1e15, maximum=1e15)
        percent = _number(args, "percent", minimum=-1e6, maximum=1e6)
        return {"mode": mode, "result": _clean(value * percent / 100)}
    if mode == "what_percent":
        part = _number(args, "part", minimum=-1e15, maximum=1e15)
        total = _number(args, "total", minimum=-1e15, maximum=1e15)
        if total == 0:
            raise ToolError("total must not be zero")
        return {"mode": mode, "result": _clean(part / total * 100)}
    if mode == "percent_change":
        old = _number(args, "old", minimum=-1e15, maximum=1e15)
        new = _number(args, "new", minimum=-1e15, maximum=1e15)
        if old == 0:
            raise ToolError("old must not be zero")
        return {"mode": mode, "result": _clean((new - old) / abs(old) * 100),
                "difference": _clean(new - old)}
    value = _number(args, "value", minimum=-1e15, maximum=1e15)
    percent = _number(args, "percent", minimum=-1e6, maximum=1e6)
    factor = 1 + percent / 100 if mode == "increase" else 1 - percent / 100
    return {"mode": mode, "result": _clean(value * factor),
            "difference": _clean(value * factor - value)}

def _compound_interest(args: dict) -> dict:
    principal = _number(args, "principal", minimum=0, maximum=1e12)
    rate = _number(args, "annual_rate_percent", minimum=-50, maximum=200)
    years = _number(args, "years", minimum=0, maximum=100)
    per_year = _integer(args, "compounds_per_year", default=12,
                        minimum=1, maximum=365)
    contribution = _number(args, "contribution_per_period", default=0,
                           minimum=0, maximum=1e9)
    periods = per_year * years
    if periods != int(periods):
        raise ToolError("years × compounds_per_year must be a whole number")
    periods = int(periods)
    period_rate = rate / 100 / per_year
    if period_rate <= -1:
        raise ToolError("rate is too negative for this compounding frequency")
    growth = (1 + period_rate) ** periods
    future = principal * growth
    if contribution:
        future += contribution * (growth - 1) / period_rate \
            if period_rate else contribution * periods
    invested = principal + contribution * periods
    if not math.isfinite(future) or future > 1e18:
        raise ToolError("result is too large")
    return {"future_value": _clean(future), "invested": _clean(invested),
            "interest": _clean(future - invested), "periods": periods}

def _loan_payment(args: dict) -> dict:
    principal = _number(args, "principal", minimum=0, maximum=1e12)
    rate = _number(args, "annual_rate_percent", minimum=0, maximum=200)
    if "months" in args:
        months = _integer(args, "months", minimum=1, maximum=1_200)
    else:
        years = _number(args, "years", minimum=0, maximum=100)
        months = round(years * 12)
        if months < 1 or abs(years * 12 - months) > 1e-9:
            raise ToolError("years must resolve to whole months, or pass months")
    monthly_rate = rate / 100 / 12
    if monthly_rate == 0:
        payment = principal / months
    else:
        payment = principal * monthly_rate / (1 - (1 + monthly_rate) ** -months)
    total = payment * months
    return {"monthly_payment": _clean(payment), "months": months,
            "total_paid": _clean(total),
            "total_interest": _clean(total - principal)}

def _bmi(args: dict) -> dict:
    weight = _number(args, "weight_kg", minimum=1, maximum=1_000)
    height = _number(args, "height", minimum=0.1, maximum=300)
    unit = _choice(args, "height_unit", {"m", "cm"}, default="m")
    metres = height if unit == "m" else height / 100
    if not 0.5 <= metres <= 2.8:
        raise ToolError("height is outside the supported range")
    value = weight / metres ** 2
    if value < 18.5:
        category, arabic = "underweight", "نحافة"
    elif value < 25:
        category, arabic = "healthy", "وزن صحي"
    elif value < 30:
        category, arabic = "overweight", "وزن زائد"
    else:
        category, arabic = "obesity", "سمنة"
    return {"bmi": _clean(value), "category": category,
            "category_arabic": arabic,
            "healthy_weight_kg": {"min": _clean(18.5 * metres ** 2),
                                  "max": _clean(24.9 * metres ** 2)}}

def _is_prime_number(number: int) -> bool:
    if number < 2:
        return False
    small_primes = (2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37)
    for prime in small_primes:
        if number == prime:
            return True
        if number % prime == 0:
            return False
    # Deterministic Miller-Rabin for 64-bit integers.
    odd_part, powers = number - 1, 0
    while odd_part % 2 == 0:
        odd_part //= 2
        powers += 1
    for base in (2, 325, 9_375, 28_178, 450_775, 9_780_504, 1_795_265_022):
        if base % number == 0:
            continue
        value = pow(base, odd_part, number)
        if value in (1, number - 1):
            continue
        for _ in range(powers - 1):
            value = value * value % number
            if value == number - 1:
                break
        else:
            return False
    return True

def _is_prime(args: dict) -> dict:
    number = _integer(args, "number", minimum=0, maximum=10 ** 18)
    return {"number": number, "is_prime": _is_prime_number(number)}

def _prime_factors(args: dict) -> dict:
    number = _integer(args, "number", minimum=2, maximum=10 ** 12)
    remaining, factors, divisor = number, [], 2
    while divisor * divisor <= remaining:
        if remaining % divisor == 0:
            exponent = 0
            while remaining % divisor == 0:
                remaining //= divisor
                exponent += 1
            factors.append({"prime": divisor, "exponent": exponent})
        divisor += 1 if divisor == 2 else 2
    if remaining > 1:
        factors.append({"prime": remaining, "exponent": 1})
    return {"number": number, "factors": factors,
            "is_prime": len(factors) == 1 and factors[0]["exponent"] == 1}

def _gcd_lcm(args: dict) -> dict:
    numbers = _integers(args, max_items=100)
    if len(numbers) < 2:
        raise ToolError("at least two numbers are required")
    if any(abs(number) > 10 ** 12 for number in numbers):
        raise ToolError("numbers are too large")
    gcd = 0
    for number in numbers:
        gcd = math.gcd(gcd, number)
    lcm = 1
    for number in numbers:
        if number == 0:
            lcm = 0
            break
        lcm = lcm // math.gcd(lcm, number) * abs(number)
        if lcm > 10 ** 18:
            raise ToolError("least common multiple is too large")
    return {"gcd": gcd, "lcm": lcm, "numbers": numbers}

def _fibonacci(args: dict) -> dict:
    if "count" in args:
        count = _integer(args, "count", minimum=1, maximum=100)
        sequence, first, second = [], 0, 1
        for _ in range(count):
            sequence.append(first)
            first, second = second, first + second
        return {"sequence": sequence, "count": count}
    number = _integer(args, "n", minimum=0, maximum=1_000)
    first, second = 0, 1
    for _ in range(number):
        first, second = second, first + second
    return {"n": number, "value": first}

_ROMAN_TABLE = ((1000, "M"), (900, "CM"), (500, "D"), (400, "CD"),
                (100, "C"), (90, "XC"), (50, "L"), (40, "XL"),
                (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I"))

def _roman_convert(args: dict) -> dict:
    if "roman" in args:
        roman = _text(args, "roman", max_chars=32, strip=True).upper()
        if not re.fullmatch(
                r"M{0,3}(CM|CD|D?C{0,3})(XC|XL|L?X{0,3})(IX|IV|V?I{0,3})",
                roman) or not roman:
            raise ToolError("invalid Roman numeral")
        values = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500,
                  "M": 1000}
        total = 0
        for index, char in enumerate(roman):
            value = values[char]
            total += -value if index + 1 < len(roman) \
                and values[roman[index + 1]] > value else value
        return {"roman": roman, "value": total}
    number = _integer(args, "value", minimum=1, maximum=3_999)
    remaining, parts = number, []
    for value, symbol in _ROMAN_TABLE:
        count, remaining = divmod(remaining, value)
        parts.append(symbol * count)
    return {"value": number, "roman": "".join(parts)}

def _base_convert(args: dict) -> dict:
    raw = args.get("value", _MISSING)
    if raw is _MISSING or isinstance(raw, bool) \
            or not isinstance(raw, (int, str)):
        raise ToolError("value must be an integer or a digit string")
    from_base = _integer(args, "from_base", default=10, minimum=2, maximum=36)
    to_base = _integer(args, "to_base", minimum=2, maximum=36)
    text = str(raw).strip().replace("_", "")
    if not text or len(text) > 128:
        raise ToolError("value is empty or too long")
    sign = -1 if text.startswith("-") else 1
    digits = text[1:] if text[:1] in "+-" else text
    if not digits or any(char not in string.digits + string.ascii_letters
                         for char in digits):
        raise ToolError("value contains invalid digits")
    try:
        decimal = sign * int(digits, from_base)
    except ValueError as exc:
        raise ToolError(f"value is not valid in base {from_base}") from exc
    if decimal == 0:
        converted = "0"
    else:
        alphabet = string.digits + string.ascii_uppercase
        remaining, parts = abs(decimal), []
        while remaining:
            remaining, remainder = divmod(remaining, to_base)
            parts.append(alphabet[remainder])
        converted = ("-" if decimal < 0 else "") + "".join(reversed(parts))
    return {"value": converted, "decimal": decimal,
            "from_base": from_base, "to_base": to_base}

def _factorial(args: dict) -> dict:
    number = _integer(args, "number", minimum=0, maximum=1_000)
    value = math.factorial(number)
    return {"number": number, "factorial": str(value),
            "digits": len(str(value))}

def _fraction_simplify(args: dict) -> dict:
    numerator = _integer(args, "numerator", minimum=-10 ** 12,
                         maximum=10 ** 12)
    denominator = _integer(args, "denominator", minimum=-10 ** 12,
                           maximum=10 ** 12)
    if denominator == 0:
        raise ToolError("denominator must not be zero")
    fraction = Fraction(numerator, denominator)
    whole, remainder = divmod(abs(fraction.numerator), fraction.denominator)
    sign = "-" if fraction < 0 else ""
    mixed = f"{sign}{whole} {remainder}/{fraction.denominator}" \
        if whole and remainder else str(fraction)
    return {"numerator": fraction.numerator,
            "denominator": fraction.denominator,
            "fraction": str(fraction), "mixed": mixed,
            "decimal": _clean(float(fraction))}

def _weighted_average(args: dict) -> dict:
    values = _numbers(args, "values")
    weights = _numbers(args, "weights")
    if len(values) != len(weights):
        raise ToolError("values and weights must have the same length")
    if any(weight < 0 for weight in weights) or sum(weights) == 0:
        raise ToolError("weights must be non-negative and not all zero")
    result = sum(v * w for v, w in zip(values, weights)) / sum(weights)
    return {"weighted_average": _clean(result), "total_weight": _clean(sum(weights))}

def _quadratic_roots(args: dict) -> dict:
    a = _number(args, "a", minimum=-1e9, maximum=1e9)
    b = _number(args, "b", minimum=-1e9, maximum=1e9)
    c = _number(args, "c", minimum=-1e9, maximum=1e9)
    if a == 0:
        raise ToolError("a must not be zero for a quadratic equation")
    discriminant = b * b - 4 * a * c
    if discriminant >= 0:
        root = math.sqrt(discriminant)
        roots = [_clean((-b - root) / (2 * a)), _clean((-b + root) / (2 * a))]
        return {"discriminant": _clean(discriminant), "roots": roots,
                "kind": "real" if discriminant else "repeated"}
    real, imaginary = -b / (2 * a), math.sqrt(-discriminant) / abs(2 * a)
    return {"discriminant": _clean(discriminant), "kind": "complex",
            "roots": [{"real": _clean(real), "imaginary": _clean(imaginary)},
                      {"real": _clean(real), "imaginary": _clean(-imaginary)}]}

def _circle_geometry(args: dict) -> dict:
    if "diameter" in args:
        diameter = _number(args, "diameter", minimum=0, maximum=1e9)
        radius = diameter / 2
    else:
        radius = _number(args, "radius", minimum=0, maximum=1e9)
        diameter = radius * 2
    return {"radius": _clean(radius), "diameter": _clean(diameter),
            "circumference": _clean(2 * math.pi * radius),
            "area": _clean(math.pi * radius ** 2)}

def _triangle_geometry(args: dict) -> dict:
    sides = _numbers(args, "sides", max_items=3)
    if len(sides) != 3 or any(side <= 0 or side > 1e9 for side in sides):
        raise ToolError("sides must be three positive numbers")
    a, b, c = sorted(sides)
    if a + b <= c:
        raise ToolError("these sides cannot form a triangle")
    semi = (a + b + c) / 2
    area = math.sqrt(semi * (semi - a) * (semi - b) * (semi - c))
    angles = []
    for opposite, first, second in ((a, b, c), (b, a, c), (c, a, b)):
        cosine = (first ** 2 + second ** 2 - opposite ** 2) / (2 * first * second)
        angles.append(_clean(math.degrees(math.acos(max(-1, min(1, cosine))))))
    kind = "equilateral" if a == c else "isosceles" if a == b or b == c \
        else "scalene"
    return {"perimeter": _clean(a + b + c), "area": _clean(area),
            "angles_degrees": angles, "kind": kind,
            "right_angled": abs(a * a + b * b - c * c) < 1e-9}

def _discount_tax(args: dict) -> dict:
    price = _number(args, "price", minimum=0, maximum=1e12)
    discount = _number(args, "discount_percent", default=0,
                       minimum=0, maximum=100)
    tax = _number(args, "tax_percent", default=0, minimum=0, maximum=100)
    after_discount = price * (1 - discount / 100)
    final = after_discount * (1 + tax / 100)
    return {"original": _clean(price), "after_discount": _clean(after_discount),
            "saved": _clean(price - after_discount),
            "tax_amount": _clean(final - after_discount),
            "final": _clean(final)}

def _ratio_split(args: dict) -> dict:
    amount = _number(args, "amount", minimum=-1e12, maximum=1e12)
    ratios = _numbers(args, "ratios", max_items=100)
    if any(ratio < 0 for ratio in ratios) or sum(ratios) == 0:
        raise ToolError("ratios must be non-negative and not all zero")
    parts = [_clean(amount * ratio / sum(ratios)) for ratio in ratios]
    return {"parts": parts, "total": _clean(sum(parts))}

def _random_integer(args: dict) -> dict:
    minimum = _integer(args, "min", minimum=-10 ** 12, maximum=10 ** 12)
    maximum = _integer(args, "max", minimum=-10 ** 12, maximum=10 ** 12)
    if maximum < minimum:
        raise ToolError("max must be at least min")
    count = _integer(args, "count", default=1, minimum=1, maximum=100)
    values = [minimum + secrets.randbelow(maximum - minimum + 1)
              for _ in range(count)]
    return {"value": values[0], "values": values, "count": count}

def _random_choice(args: dict) -> dict:
    values = _list(args, "values")
    _check_json_value(values)
    count = _integer(args, "count", default=1, minimum=1, maximum=100)
    replace = _boolean(args, "replace", True)
    if not replace and count > len(values):
        raise ToolError("count exceeds the number of values without replacement")
    pool = list(values)
    chosen = []
    for _ in range(count):
        index = secrets.randbelow(len(pool))
        chosen.append(pool[index] if replace else pool.pop(index))
    return {"choice": chosen[0], "choices": chosen, "count": count}

# Descriptive statistics tools: pure handlers over bounded input.

def _quantile(ordered: list[float], fraction: float) -> float:
    """Linear-interpolation quantile of an already-sorted list."""
    if len(ordered) == 1:
        return ordered[0]
    position = fraction * (len(ordered) - 1)
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)

def _descriptive_stats(args: dict) -> dict:
    """Mean/median/mode, spread, quartiles and IQR outliers."""
    values = _numbers(args)
    ordered = sorted(values)
    count = len(values)
    mean = sum(values) / count
    variance = sum((value - mean) ** 2 for value in values) / count
    sample_variance = (sum((value - mean) ** 2 for value in values)
                       / (count - 1)) if count > 1 else 0.0
    frequencies = Counter(values)
    top = max(frequencies.values())
    modes = sorted(value for value, hits in frequencies.items() if hits == top)
    q1, median, q3 = (_quantile(ordered, 0.25), _quantile(ordered, 0.5),
                      _quantile(ordered, 0.75))
    iqr = q3 - q1
    low_fence, high_fence = q1 - 1.5 * iqr, q3 + 1.5 * iqr
    outliers = [value for value in ordered
                if value < low_fence or value > high_fence]
    stdev = math.sqrt(variance)
    return {
        "count": count, "sum": _clean(sum(values)), "mean": _clean(mean),
        "median": _clean(median),
        "modes": [_clean(mode) for mode in modes] if top > 1 else [],
        "mode_frequency": top, "min": _clean(ordered[0]),
        "max": _clean(ordered[-1]), "range": _clean(ordered[-1] - ordered[0]),
        "variance": _clean(variance), "stdev": _clean(stdev),
        "sample_variance": _clean(sample_variance),
        "sample_stdev": _clean(math.sqrt(sample_variance)),
        "q1": _clean(q1), "q3": _clean(q3), "iqr": _clean(iqr),
        "p10": _clean(_quantile(ordered, 0.10)),
        "p90": _clean(_quantile(ordered, 0.90)),
        "outliers": [_clean(value) for value in outliers[:50]],
        "outlier_count": len(outliers),
        "coefficient_of_variation_percent": (
            _clean(stdev * 100 / abs(mean)) if mean else None),
    }

def _ranks(values: list[float]) -> list[float]:
    """Average ranks (ties share the mean rank), for Spearman."""
    order = sorted(range(len(values)), key=lambda index: values[index])
    ranks = [0.0] * len(values)
    position = 0
    while position < len(order):
        end = position
        while (end + 1 < len(order)
               and values[order[end + 1]] == values[order[position]]):
            end += 1
        average = (position + end) / 2 + 1
        for slot in range(position, end + 1):
            ranks[order[slot]] = average
        position = end + 1
    return ranks

def _pearson(x_values: list[float], y_values: list[float]) -> float | None:
    count = len(x_values)
    mean_x, mean_y = sum(x_values) / count, sum(y_values) / count
    numerator = sum((x - mean_x) * (y - mean_y)
                    for x, y in zip(x_values, y_values))
    spread = math.sqrt(sum((x - mean_x) ** 2 for x in x_values)
                       * sum((y - mean_y) ** 2 for y in y_values))
    return numerator / spread if spread else None

def _correlation(args: dict) -> dict:
    """Pearson + Spearman correlation with a plain-language strength."""
    x_values, y_values = _numbers(args, "x"), _numbers(args, "y")
    if len(x_values) != len(y_values):
        raise ToolError("x and y must have the same length")
    if len(x_values) < 2:
        raise ToolError("at least two paired values are required")
    pearson = _pearson(x_values, y_values)
    spearman = _pearson(_ranks(x_values), _ranks(y_values))
    if pearson is None:
        raise ToolError("correlation is undefined for a constant series")
    magnitude = abs(pearson)
    strength = ("very_strong" if magnitude >= 0.9 else
                "strong" if magnitude >= 0.7 else
                "moderate" if magnitude >= 0.4 else
                "weak" if magnitude >= 0.2 else "negligible")
    return {
        "pairs": len(x_values), "pearson_r": _clean(pearson),
        "spearman_rho": _clean(spearman) if spearman is not None else None,
        "r_squared": _clean(pearson ** 2), "strength": strength,
        "direction": ("positive" if pearson > 0 else
                      "negative" if pearson < 0 else "none"),
    }

def _moving_average(args: dict) -> dict:
    """Simple, weighted or exponential moving average of a series."""
    values = _numbers(args)
    mode = _choice(args, "mode", {"simple", "weighted", "exponential"},
                   default="simple")
    if mode == "exponential":
        alpha = _number(args, "alpha", default=0.3, minimum=0.01, maximum=1.0)
        smoothed, current = [], values[0]
        for value in values:
            current = alpha * value + (1 - alpha) * current
            smoothed.append(_clean(current))
        return {"mode": mode, "alpha": alpha, "values": smoothed,
                "latest": smoothed[-1], "count": len(values)}
    window = _integer(args, "window", default=3, minimum=1, maximum=100)
    if window > len(values):
        raise ToolError("window must not exceed the number of values")
    averaged = []
    for start in range(len(values) - window + 1):
        chunk = values[start:start + window]
        if mode == "weighted":
            weights = list(range(1, window + 1))
            averaged.append(_clean(
                sum(v * w for v, w in zip(chunk, weights)) / sum(weights)))
        else:
            averaged.append(_clean(sum(chunk) / window))
    trend = ("rising" if len(averaged) > 1 and averaged[-1] > averaged[0]
             else "falling" if len(averaged) > 1
             and averaged[-1] < averaged[0] else "flat")
    return {"mode": mode, "window": window, "values": averaged,
            "latest": averaged[-1], "trend": trend, "count": len(values)}

def _histogram(args: dict) -> dict:
    """Equal-width histogram bins with counts and percentages."""
    values = _numbers(args)
    bins = _integer(args, "bins", default=5, minimum=1, maximum=50)
    low, high = min(values), max(values)
    if low == high:
        return {"bins": [{"from": _clean(low), "to": _clean(high),
                          "count": len(values), "percent": 100.0}],
                "bin_width": 0.0, "count": len(values),
                "min": _clean(low), "max": _clean(high)}
    width = (high - low) / bins
    counts = [0] * bins
    for value in values:
        slot = min(int((value - low) / width), bins - 1)
        counts[slot] += 1
    return {
        "bins": [{"from": _clean(low + index * width),
                  "to": _clean(low + (index + 1) * width),
                  "count": counts[index],
                  "percent": _clean(counts[index] * 100 / len(values))}
                 for index in range(bins)],
        "bin_width": _clean(width), "count": len(values),
        "min": _clean(low), "max": _clean(high),
        "busiest_bin": counts.index(max(counts)),
    }

def _cagr(args: dict) -> dict:
    """Compound annual growth rate, doubling time and a projection."""
    start = _number(args, "start", minimum=0)
    end = _number(args, "end", minimum=0)
    years = _number(args, "years", minimum=0)
    if start <= 0 or years <= 0:
        raise ToolError("start and years must be positive")
    projection_years = _number(args, "projection_years", default=0,
                               minimum=0, maximum=100)
    ratio = end / start
    cagr = ratio ** (1 / years) - 1 if ratio > 0 else -1.0
    doubling = (math.log(2) / math.log(1 + cagr)
                if cagr > 0 else None)
    return {
        "start": _clean(start), "end": _clean(end), "years": _clean(years),
        "total_growth_percent": _clean((ratio - 1) * 100),
        "cagr_percent": _clean(cagr * 100),
        "doubling_years": _clean(doubling) if doubling else None,
        "rule_of_72_years": (_clean(72 / (cagr * 100))
                             if cagr > 0 else None),
        "projected_value": (_clean(end * (1 + cagr) ** projection_years)
                            if projection_years else None),
        "projection_years": _clean(projection_years),
    }
