"""Lightweight runtime metrics: request counts and per-user totals.

Counters live in process memory and reset on restart; database totals are
read live. Nothing here exposes another user's data or any secret.
"""
import threading
import time
from collections import Counter

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from nova_api.models import (
    AgentAssignment,
    Approval,
    AuditEvent,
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


def record_request(method: str, status_code: int,
                   duration_ms: float | None = None) -> None:
    global _LATENCY_TOTAL_MS, _LATENCY_COUNT
    with _LOCK:
        _REQUESTS[method] += 1
        if status_code >= 400:
            _ERRORS[status_code] += 1
        if duration_ms is not None and duration_ms >= 0:
            _LATENCY_COUNT += 1
            _LATENCY_TOTAL_MS += duration_ms
            for bucket in _LATENCY_BUCKETS_MS:
                if duration_ms <= bucket:
                    _LATENCY[bucket] += 1
                    break
            else:
                _LATENCY["over"] += 1


def _latency_snapshot() -> dict:
    """Average and bucketed latency; caller must hold the lock."""
    if not _LATENCY_COUNT:
        return {"samples": 0, "average_ms": None, "buckets_ms": {}}
    cumulative = 0
    p95_bucket = "over"
    for bucket in _LATENCY_BUCKETS_MS:
        cumulative += _LATENCY.get(bucket, 0)
        if cumulative >= 0.95 * _LATENCY_COUNT:
            p95_bucket = bucket
            break
    return {
        "samples": _LATENCY_COUNT,
        "average_ms": round(_LATENCY_TOTAL_MS / _LATENCY_COUNT, 2),
        "p95_within_ms": p95_bucket,
        "buckets_ms": {str(k): v for k, v in sorted(
            _LATENCY.items(), key=lambda item: str(item[0]))},
    }


def runtime_snapshot() -> dict:
    with _LOCK:
        requests = dict(_REQUESTS)
        errors = {str(code): count for code, count in _ERRORS.items()}
        latency = _latency_snapshot()
    return {
        "uptime_seconds": round(time.monotonic() - _STARTED, 1),
        "requests_by_method": requests,
        "total_requests": sum(requests.values()),
        "errors_by_status": errors,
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
