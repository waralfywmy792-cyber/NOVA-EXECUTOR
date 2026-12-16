"""Tool Registry: every executable tool declares its permission and risk.

Only tools registered here can run. Each tool states the permission it needs,
its risk level, and whether a human approval is required before execution.
Safe local tools run immediately; anything touching the outside world must be
registered as high risk with approval required, and is refused until an
approval flow supplies that approval.

All local tools are pure functions over bounded input: they never touch the
filesystem, network, environment, or a shell. Handlers validate types, ranges
and sizes themselves instead of trusting the caller, because tool arguments
ultimately come from users and models.
"""
from __future__ import annotations

import ast
import base64
import binascii
import calendar
import copy
import csv
import difflib
import hashlib
import io
import ipaddress
import json
import math
import operator
import re
import secrets
import statistics
import string
import textwrap
import unicodedata
import uuid
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from fractions import Fraction
from urllib.parse import quote, unquote, urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

MAX_TEXT_CHARS = 20_000
MAX_JSON_CHARS = 50_000
MAX_LIST_ITEMS = 1_000
MAX_LINES = 2_000
MAX_ARGS_CHARS = 100_000
MAX_ARGS_DEPTH = 30
MAX_ARGS_ITEMS = 10_000


class ToolError(ValueError):
    pass


class ToolApprovalRequired(ToolError):
    pass


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    permission: str
    risk: str  # low | medium | high
    requires_approval: bool
    handler: Callable[[dict], dict]
    category: str = "general"
    examples: tuple[dict, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[a-z][a-z0-9_]*", self.name):
            raise ValueError(f"invalid tool name: {self.name!r}")
        if self.risk not in {"low", "medium", "high"}:
            raise ValueError(f"invalid risk for {self.name}: {self.risk!r}")
        if self.risk == "high" and not self.requires_approval:
            raise ValueError(f"high-risk tool {self.name} must require approval")
        if not self.permission or not self.category:
            raise ValueError(f"tool {self.name} needs a permission and a category")
        if not all(isinstance(example, dict) for example in self.examples):
            raise ValueError(f"tool {self.name} examples must be objects")

    def public(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "permission": self.permission,
            "risk": self.risk,
            "requires_approval": self.requires_approval,
            "category": self.category,
            "examples": copy.deepcopy(list(self.examples)),
        }


def _tool(name, description, permission, handler, category, example):
    """Register a safe local tool: low risk, no approval, one real example."""
    return Tool(name, description, permission, "low", False, handler,
                category, (example,))


# --------------------------------------------------------------------------
# Shared argument validation
# --------------------------------------------------------------------------

_MISSING = object()


def _text(args: dict, key: str = "text", *, max_chars: int = MAX_TEXT_CHARS,
          allow_empty: bool = False, strip: bool = False) -> str:
    value = args.get(key, _MISSING)
    if value is _MISSING:
        raise ToolError(f"{key} is required")
    if not isinstance(value, str):
        raise ToolError(f"{key} must be a string")
    if len(value) > max_chars:
        raise ToolError(f"{key} is too large (max {max_chars} characters)")
    if strip:
        value = value.strip()
    if not allow_empty and not value.strip():
        raise ToolError(f"{key} must not be empty")
    return value


def _number(args: dict, key: str, *, default=_MISSING,
            minimum: float | None = None, maximum: float | None = None) -> float:
    value = args.get(key, default)
    if value is _MISSING:
        raise ToolError(f"{key} is required")
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ToolError(f"{key} must be a number")
    try:
        number = float(str(value).strip()) if isinstance(value, str) else float(value)
    except (TypeError, ValueError) as exc:
        raise ToolError(f"{key} must be a number") from exc
    if not math.isfinite(number):
        raise ToolError(f"{key} must be finite")
    if minimum is not None and number < minimum:
        raise ToolError(f"{key} must be at least {minimum:g}")
    if maximum is not None and number > maximum:
        raise ToolError(f"{key} must be at most {maximum:g}")
    return number


def _integer(args: dict, key: str, *, default=_MISSING,
             minimum: int | None = None, maximum: int | None = None) -> int:
    value = args.get(key, default)
    if value is _MISSING:
        raise ToolError(f"{key} is required")
    if isinstance(value, bool):
        raise ToolError(f"{key} must be an integer")
    if isinstance(value, float):
        if not value.is_integer():
            raise ToolError(f"{key} must be an integer")
        value = int(value)
    elif isinstance(value, str):
        text = value.strip()
        if not re.fullmatch(r"[+-]?\d+", text):
            raise ToolError(f"{key} must be an integer")
        value = int(text)
    elif not isinstance(value, int):
        raise ToolError(f"{key} must be an integer")
    if minimum is not None and value < minimum:
        raise ToolError(f"{key} must be at least {minimum}")
    if maximum is not None and value > maximum:
        raise ToolError(f"{key} must be at most {maximum}")
    return value


def _boolean(args: dict, key: str, default: bool = False) -> bool:
    value = args.get(key, default)
    if not isinstance(value, bool):
        raise ToolError(f"{key} must be true or false")
    return value


def _choice(args: dict, key: str, choices, default=_MISSING) -> str:
    value = args.get(key, default)
    if value is _MISSING:
        raise ToolError(f"{key} is required")
    value = str(value).strip().lower()
    if value not in choices:
        raise ToolError(f"{key} must be one of: {', '.join(sorted(choices))}")
    return value


def _list(args: dict, key: str, *, max_items: int = MAX_LIST_ITEMS,
          allow_empty: bool = False) -> list:
    value = args.get(key, _MISSING)
    if value is _MISSING:
        raise ToolError(f"{key} is required")
    if not isinstance(value, list):
        raise ToolError(f"{key} must be a list")
    if len(value) > max_items:
        raise ToolError(f"{key} has too many items (max {max_items})")
    if not allow_empty and not value:
        raise ToolError(f"{key} must not be empty")
    return value


def _numbers(args: dict, key: str = "numbers", *,
             max_items: int = MAX_LIST_ITEMS) -> list[float]:
    values = _list(args, key, max_items=max_items)
    numbers = []
    for index, value in enumerate(values):
        numbers.append(_number({key: value}, key))
        if not math.isfinite(numbers[-1]):  # pragma: no cover - _number checks
            raise ToolError(f"{key}[{index}] must be finite")
    return numbers


def _integers(args: dict, key: str = "numbers", *,
              max_items: int = MAX_LIST_ITEMS) -> list[int]:
    return [_integer({"v": value}, "v") for value in _list(args, key, max_items=max_items)]


def _check_json_value(value, *, max_depth: int = 20, max_items: int = 5_000):
    """Iteratively bound a parsed JSON-like value (depth, size, scalars)."""
    stack = [(value, 0)]
    seen = 0
    while stack:
        item, depth = stack.pop()
        seen += 1
        if seen > max_items:
            raise ToolError("JSON value has too many items")
        if depth > max_depth:
            raise ToolError("JSON value is nested too deeply")
        if isinstance(item, dict):
            for key, child in item.items():
                if not isinstance(key, str):
                    raise ToolError("JSON object keys must be strings")
                stack.append((child, depth + 1))
        elif isinstance(item, list):
            stack.extend((child, depth + 1) for child in item)
        elif isinstance(item, float):
            if not math.isfinite(item):
                raise ToolError("JSON numbers must be finite")
        elif item is not None and not isinstance(item, (str, int, bool)):
            raise ToolError(f"unsupported JSON value type: {type(item).__name__}")
    return value


def _json_value(args: dict):
    """Accept either a JSON string under ``json`` or a value under ``data``."""
    if "data" in args:
        return _check_json_value(args["data"])
    raw = _text(args, "json", max_chars=MAX_JSON_CHARS)
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise ToolError("invalid JSON") from exc
    return _check_json_value(value)


def _clean(value: float) -> float:
    """Avoid returning -0.0 and long binary-float tails in results."""
    if value == 0:
        return 0.0
    return round(value, 10) if abs(value) < 1e15 else value


def _parse_date(value, key: str = "date") -> date:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value.strip()):
        raise ToolError(f"{key} must be YYYY-MM-DD")
    try:
        return date.fromisoformat(value.strip())
    except ValueError as exc:
        raise ToolError(f"{key} must be a real calendar date (YYYY-MM-DD)") from exc


def _date_arg(args: dict, key: str = "date") -> date:
    if key not in args:
        raise ToolError(f"{key} is required")
    return _parse_date(args[key], key)


def _parse_datetime(value, key: str = "datetime") -> datetime:
    if not isinstance(value, str) or len(value) > 64:
        raise ToolError(f"{key} must be an ISO 8601 datetime string")
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ToolError(f"{key} must be an ISO 8601 datetime string") from exc
    return parsed


# --------------------------------------------------------------------------
# Original tools (hardened)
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


# --------------------------------------------------------------------------
# Arabic and general text tools
# --------------------------------------------------------------------------

_DIACRITICS = re.compile(r"[\u064b-\u065f\u0670\u06d6-\u06ed]")
_TATWEEL = "\u0640"
_ARABIC_INDIC = "٠١٢٣٤٥٦٧٨٩"
_EASTERN_ARABIC = "۰۱۲۳۴۵۶۷۸۹"
_TO_WESTERN = str.maketrans({**{c: str(i) for i, c in enumerate(_ARABIC_INDIC)},
                             **{c: str(i) for i, c in enumerate(_EASTERN_ARABIC)}})


def _arabic_normalize(args: dict) -> dict:
    text = unicodedata.normalize("NFC", _text(args))
    if _boolean(args, "remove_diacritics", True):
        text = _DIACRITICS.sub("", text)
    if _boolean(args, "remove_tatweel", True):
        text = text.replace(_TATWEEL, "")
    text = re.sub(r"[إأآٱ]", "ا", text)
    text = text.replace("ى", "ي")
    if _boolean(args, "normalize_ta_marbuta", True):
        text = text.replace("ة", "ه")
    if _boolean(args, "normalize_hamza", True):
        text = text.replace("ؤ", "و").replace("ئ", "ي")
    if _boolean(args, "collapse_whitespace", True):
        text = re.sub(r"\s+", " ", text).strip()
    return {"text": text}


def _arabic_strip_diacritics(args: dict) -> dict:
    text = _text(args)
    diacritics = len(_DIACRITICS.findall(text))
    tatweel = text.count(_TATWEEL)
    cleaned = _DIACRITICS.sub("", text)
    if _boolean(args, "remove_tatweel", True):
        cleaned = cleaned.replace(_TATWEEL, "")
    else:
        tatweel = 0
    return {"text": cleaned, "removed_diacritics": diacritics,
            "removed_tatweel": tatweel}


def _arabic_digits_convert(args: dict) -> dict:
    text = _text(args)
    direction = _choice(args, "direction",
                        {"to_western", "to_arabic", "to_eastern"},
                        default="to_western")
    if direction == "to_western":
        table, sources = _TO_WESTERN, _ARABIC_INDIC + _EASTERN_ARABIC
    else:
        target = _ARABIC_INDIC if direction == "to_arabic" else _EASTERN_ARABIC
        # Normalise any Arabic digit form first so mixed input converts fully.
        text = text.translate(_TO_WESTERN)
        table = str.maketrans({str(i): target[i] for i in range(10)})
        sources = string.digits
    converted = sum(1 for char in text if char in sources)
    return {"text": text.translate(table), "converted_digits": converted,
            "direction": direction}


def _extract_hashtags_mentions(args: dict) -> dict:
    text = _text(args)
    hashtags = re.findall(r"(?<![\w#])#([\w\u0600-\u06ff][\w\u0600-\u06ff-]*)",
                          text, flags=re.UNICODE)
    mentions = [name.rstrip(".") for name in
                re.findall(r"(?<![\w.@])@([\w.]{1,30})", text)]
    mentions = [name for name in mentions if name and ".." not in name]
    if _boolean(args, "unique", True):
        hashtags = list(dict.fromkeys(hashtags))
        mentions = list(dict.fromkeys(mentions))
    return {"hashtags": hashtags[:100], "mentions": mentions[:100],
            "hashtag_count": len(hashtags), "mention_count": len(mentions)}


_ABBREVIATIONS = ("mr", "mrs", "ms", "dr", "prof", "sr", "jr", "st",
                  "e.g", "i.e", "etc", "د", "م", "أ")


def _split_sentence_text(text: str) -> list[str]:
    protected = text
    placeholders: dict[str, str] = {}

    def protect(match: re.Match) -> str:
        key = f"\ue000{len(placeholders)}\ue001"
        placeholders[key] = match.group(0)
        return key

    # Decimals (3.14) and known abbreviations (Dr. / د.) are not boundaries.
    protected = re.sub(r"\d\.\d", protect, protected)
    pattern = r"(?i)\b(?:" + "|".join(re.escape(a) for a in _ABBREVIATIONS) + r")\."
    protected = re.sub(pattern, protect, protected)
    parts = re.findall(r"[^.!?؟…\n]+(?:[.!?؟…]+|$)", protected)
    sentences = []
    for part in parts:
        for key, original in placeholders.items():
            part = part.replace(key, original)
        part = part.strip()
        if part:
            sentences.append(part)
    return sentences


def _split_sentences(args: dict) -> dict:
    sentences = _split_sentence_text(_text(args))
    if len(sentences) > 500:
        raise ToolError("too many sentences (max 500)")
    return {"sentences": sentences, "count": len(sentences)}


def _reading_time(args: dict) -> dict:
    text = _text(args)
    words = re.findall(r"[^\W_]+", text, flags=re.UNICODE)
    arabic_letters = len(re.findall(r"[\u0600-\u06ff]", text))
    letters = len(re.findall(r"[^\W\d_]", text, flags=re.UNICODE))
    language = "arabic" if letters and arabic_letters / letters > 0.5 else "other"
    default_wpm = 180 if language == "arabic" else 220
    wpm = _integer(args, "words_per_minute", default=default_wpm,
                   minimum=50, maximum=1_000)
    seconds = math.ceil(len(words) / wpm * 60) if words else 0
    return {"words": len(words), "language": language,
            "words_per_minute": wpm, "seconds": seconds,
            "minutes": _clean(seconds / 60),
            "formatted": f"{seconds // 60}:{seconds % 60:02d}"}


def _lines(args: dict) -> list[str]:
    lines = _text(args).splitlines()
    if len(lines) > MAX_LINES:
        raise ToolError(f"too many lines (max {MAX_LINES})")
    return lines


def _natural_key(line: str):
    return [int(part) if part.isdigit() else part.lower()
            for part in re.split(r"(\d+)", line)]


def _sort_lines(args: dict) -> dict:
    lines = _lines(args)
    if _boolean(args, "remove_empty", True):
        lines = [line for line in lines if line.strip()]
    if _boolean(args, "unique", False):
        lines = list(dict.fromkeys(lines))
    if _boolean(args, "numeric", False):
        key = _natural_key
    elif _boolean(args, "case_sensitive", False):
        key = None
    else:
        key = str.lower
    ordered = sorted(lines, key=key, reverse=_boolean(args, "reverse", False))
    return {"text": "\n".join(ordered), "lines": ordered, "count": len(ordered)}


def _dedupe_lines(args: dict) -> dict:
    lines = _lines(args)
    trim = _boolean(args, "trim", True)
    case_sensitive = _boolean(args, "case_sensitive", False)
    seen: set[str] = set()
    kept: list[str] = []
    for line in lines:
        candidate = line.strip() if trim else line
        if _boolean(args, "remove_empty", True) and not candidate.strip():
            continue
        marker = candidate if case_sensitive else candidate.lower()
        if marker in seen:
            continue
        seen.add(marker)
        kept.append(candidate)
    return {"text": "\n".join(kept), "lines": kept, "count": len(kept),
            "removed": len(lines) - len(kept)}


def _word_set(text: str) -> set[str]:
    normalized = _arabic_normalize({"text": text})["text"].lower()
    return set(re.findall(r"[^\W_]+", normalized, flags=re.UNICODE))


def _text_similarity(args: dict) -> dict:
    first = _text(args, "text", max_chars=5_000)
    second = _text(args, "other", max_chars=5_000)
    words_a, words_b = _word_set(first), _word_set(second)
    union = words_a | words_b
    jaccard = len(words_a & words_b) / len(union) if union else 1.0
    ratio = difflib.SequenceMatcher(None, first.lower(), second.lower()).ratio()
    return {"jaccard": _clean(jaccard), "sequence_ratio": _clean(ratio),
            "common_words": sorted(words_a & words_b)[:100],
            "only_first": sorted(words_a - words_b)[:100],
            "only_second": sorted(words_b - words_a)[:100]}


def _count_occurrences(args: dict) -> dict:
    text = _text(args, allow_empty=True)
    needle = _text(args, "needle", max_chars=500)
    if not _boolean(args, "case_sensitive", False):
        text, needle = text.lower(), needle.lower()
    if _boolean(args, "overlapping", False):
        count = sum(1 for i in range(len(text) - len(needle) + 1)
                    if text.startswith(needle, i))
    else:
        count = text.count(needle)
    return {"count": count}


def _replace_text(args: dict) -> dict:
    text = _text(args, allow_empty=True)
    find = _text(args, "find", max_chars=500)
    replacement = _text(args, "replacement", max_chars=2_000, allow_empty=True)
    limit = _integer(args, "count", default=0, minimum=0, maximum=10_000)
    occurrences = text.count(find)
    replaced = occurrences if limit == 0 else min(limit, occurrences)
    result = text.replace(find, replacement, limit if limit else -1)
    if len(result) > 50_000:
        raise ToolError("resulting text is too large")
    return {"text": result, "replaced": replaced}


def _extract_numbers(args: dict) -> dict:
    text = _text(args).translate(_TO_WESTERN) \
        .replace("٫", ".").replace("٬", ",")
    found = re.findall(r"[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?|[+-]?\d+(?:\.\d+)?",
                       text)
    if len(found) > 500:
        raise ToolError("too many numbers (max 500)")
    numbers = []
    for item in found:
        cleaned = item.replace(",", "")
        numbers.append(float(cleaned) if "." in cleaned else int(cleaned))
    return {"numbers": numbers, "count": len(numbers)}


def _case_convert(args: dict) -> dict:
    text = _text(args, max_chars=5_000)
    mode = _choice(args, "mode",
                   {"upper", "lower", "title", "capitalize", "sentence",
                    "swap", "snake", "kebab", "camel", "pascal"})
    if mode in {"snake", "kebab", "camel", "pascal"}:
        words = re.findall(r"[^\W_]+", text.lower(), flags=re.UNICODE)
        if not words:
            raise ToolError("text contains no words")
        if mode == "snake":
            result = "_".join(words)
        elif mode == "kebab":
            result = "-".join(words)
        elif mode == "camel":
            result = words[0] + "".join(word.title() for word in words[1:])
        else:
            result = "".join(word.title() for word in words)
    elif mode == "sentence":
        result = re.sub(r"(^\s*\w|[.!?؟]\s+\w)",
                        lambda m: m.group(0).upper(), text.lower())
    else:
        result = {"upper": str.upper, "lower": str.lower, "title": str.title,
                  "capitalize": str.capitalize, "swap": str.swapcase}[mode](text)
    return {"text": result, "mode": mode}


def _wrap_text(args: dict) -> dict:
    text = _text(args)
    width = _integer(args, "width", default=80, minimum=10, maximum=200)
    wrapped = textwrap.fill(text, width=width, break_long_words=False,
                            break_on_hyphens=False)
    return {"text": wrapped, "lines": wrapped.count("\n") + 1 if wrapped else 0}


# --------------------------------------------------------------------------
# Data tools: JSON, CSV, markdown
# --------------------------------------------------------------------------

def _json_flatten(args: dict) -> dict:
    value = _json_value(args)
    separator = _text(args, "separator", max_chars=3, allow_empty=True) \
        if "separator" in args else "."
    flatten_lists = _boolean(args, "flatten_lists", True)
    flat: dict = {}
    stack = [("", value)]
    while stack:
        path, item = stack.pop()
        if isinstance(item, dict) and item:
            for key in reversed(list(item)):
                child = f"{path}{separator}{key}" if path else key
                stack.append((child, item[key]))
        elif isinstance(item, list) and item and flatten_lists:
            for index in range(len(item) - 1, -1, -1):
                child = f"{path}{separator}{index}" if path else str(index)
                stack.append((child, item[index]))
        else:
            flat[path or "$"] = item
        if len(flat) > 5_000:
            raise ToolError("flattened JSON has too many entries")
    # Stack traversal visits siblings in order; rebuild to keep that order.
    return {"flat": flat, "count": len(flat)}


def _json_keys(args: dict) -> dict:
    value = _json_value(args)
    paths: list[str] = []
    leaf_paths: list[str] = []
    types: Counter = Counter()
    max_depth = 0
    stack = [("$", value, 0)]
    while stack:
        path, item, depth = stack.pop()
        max_depth = max(max_depth, depth)
        types[type(item).__name__] += 1
        if isinstance(item, dict) and item:
            if path != "$":
                paths.append(path)
            for key in reversed(list(item)):
                stack.append((f"{path}.{key}", item[key], depth + 1))
        elif isinstance(item, list) and item:
            if path != "$":
                paths.append(path)
            for index in range(len(item) - 1, -1, -1):
                stack.append((f"{path}[{index}]", item[index], depth + 1))
        else:
            leaf_paths.append(path)
        if len(paths) + len(leaf_paths) > 5_000:
            raise ToolError("JSON has too many paths")
    return {"paths": paths, "leaf_paths": leaf_paths,
            "types": dict(types), "max_depth": max_depth}


def _json_pick(args: dict) -> dict:
    value = _json_value(args)
    wanted = _list(args, "paths", max_items=100)
    picked: dict = {}
    missing: list[str] = []
    for raw_path in wanted:
        if not isinstance(raw_path, str) or not raw_path.strip() \
                or len(raw_path) > 200:
            raise ToolError("paths must be non-empty strings")
        path = raw_path.strip().removeprefix("$.").removeprefix("$")
        parts = [part for part in re.split(r"\.|\[(\d+)\]", path)
                 if part not in (None, "")]
        current = value
        try:
            for part in parts:
                if isinstance(current, list):
                    current = current[int(part)]
                elif isinstance(current, dict):
                    current = current[part]
                else:
                    raise KeyError(part)
            picked[raw_path] = current
        except (KeyError, IndexError, ValueError, TypeError):
            missing.append(raw_path)
    return {"values": picked, "missing": missing}


def _csv_stats(args: dict) -> dict:
    raw = _text(args, "csv", max_chars=MAX_JSON_CHARS)
    delimiter = args.get("delimiter")
    if delimiter is not None and not isinstance(delimiter, str):
        raise ToolError("delimiter must be a string")
    fields, rows, used = _read_csv(raw, delimiter)
    columns = {}
    for field_name in fields:
        values = [row[field_name].strip() for row in rows]
        present = [value for value in values if value != ""]
        numeric = []
        for value in present:
            try:
                number = float(value.translate(_TO_WESTERN).replace(",", ""))
            except ValueError:
                continue
            if math.isfinite(number):
                numeric.append(number)
        column = {"count": len(present), "missing": len(values) - len(present),
                  "unique": len(set(present)),
                  "top_values": [{"value": v, "count": c} for v, c in
                                 Counter(present).most_common(5)]}
        if numeric:
            column["numeric"] = {
                "count": len(numeric), "min": min(numeric), "max": max(numeric),
                "mean": _clean(statistics.fmean(numeric)),
                "median": _clean(statistics.median(numeric)),
                "sum": _clean(sum(numeric)),
            }
        columns[field_name] = column
    return {"rows": len(rows), "columns": columns, "delimiter": used}


def _markdown_cell(value) -> str:
    if value is None:
        text = ""
    elif isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, (dict, list)):
        text = json.dumps(value, ensure_ascii=False)
    else:
        text = str(value)
    if len(text) > 1_000:
        raise ToolError("table cell is too large")
    return text.replace("\\", "\\\\").replace("|", "\\|") \
        .replace("\r\n", "<br>").replace("\n", "<br>")


def _markdown_table_from(headers, rows, alignments=None) -> str:
    if not headers or len(headers) > 50:
        raise ToolError("table needs between 1 and 50 columns")
    if len(rows) > 500:
        raise ToolError("table has too many rows (max 500)")
    marks = {"left": ":---", "center": ":---:", "right": "---:"}
    if alignments is None:
        alignments = ["left"] * len(headers)
    if len(alignments) != len(headers) or \
            any(item not in marks for item in alignments):
        raise ToolError("alignments must match the columns (left/center/right)")
    lines = ["| " + " | ".join(_markdown_cell(h) for h in headers) + " |",
             "| " + " | ".join(marks[a] for a in alignments) + " |"]
    for row in rows:
        if len(row) != len(headers):
            raise ToolError("every row must match the number of columns")
        lines.append("| " + " | ".join(_markdown_cell(c) for c in row) + " |")
    return "\n".join(lines)


def _markdown_table(args: dict) -> dict:
    rows = _list(args, "rows", max_items=500, allow_empty=True)
    alignments = args.get("alignments")
    if alignments is not None:
        if not isinstance(alignments, list) or \
                not all(isinstance(a, str) for a in alignments):
            raise ToolError("alignments must be a list of strings")
        alignments = [a.lower() for a in alignments]
    if rows and all(isinstance(row, dict) for row in rows):
        headers = args.get("headers")
        if headers is None:
            headers = list(dict.fromkeys(
                key for row in rows for key in row))
        if not isinstance(headers, list) or \
                not all(isinstance(h, str) for h in headers):
            raise ToolError("headers must be a list of strings")
        table_rows = [[row.get(header) for header in headers] for row in rows]
    else:
        headers = args.get("headers")
        if not isinstance(headers, list) or \
                not all(isinstance(h, str) for h in headers):
            raise ToolError("headers (list of strings) is required for list rows")
        if not all(isinstance(row, list) for row in rows):
            raise ToolError("rows must be objects or lists")
        table_rows = rows
    _check_json_value({"headers": headers, "rows": table_rows})
    table = _markdown_table_from(headers, table_rows, alignments)
    return {"markdown": table, "rows": len(table_rows), "columns": len(headers)}


def _csv_to_markdown(args: dict) -> dict:
    raw = _text(args, "csv", max_chars=MAX_JSON_CHARS)
    delimiter = args.get("delimiter")
    if delimiter is not None and not isinstance(delimiter, str):
        raise ToolError("delimiter must be a string")
    fields, rows, _ = _read_csv(raw, delimiter)
    table = _markdown_table_from(
        fields, [[row[field_name] for field_name in fields] for row in rows])
    return {"markdown": table, "rows": len(rows), "columns": len(fields)}


def _json_to_csv(args: dict) -> dict:
    rows = _list(args, "rows", max_items=500)
    if not all(isinstance(row, dict) for row in rows):
        raise ToolError("rows must be a list of objects")
    _check_json_value(rows)
    headers = list(dict.fromkeys(key for row in rows for key in row))
    if not headers or len(headers) > 100:
        raise ToolError("rows need between 1 and 100 columns")
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=headers, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({
            header: ("" if row.get(header) is None else
                     json.dumps(row[header], ensure_ascii=False)
                     if isinstance(row.get(header), (dict, list))
                     else row.get(header))
            for header in headers})
    return {"csv": buffer.getvalue(), "rows": len(rows), "columns": headers}


def _key_value_parse(args: dict) -> dict:
    text = _text(args)
    on_duplicate = _choice(args, "on_duplicate",
                           {"last", "first", "list", "error"}, default="last")
    values: dict = {}
    duplicates: list[str] = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = re.match(r"^([^=:]{1,100})\s*[=:]\s*(.*)$", line)
        if not match:
            raise ToolError(f"line {line_number} is not key=value")
        key, value = match.group(1).strip(), match.group(2).strip()
        if key in values:
            duplicates.append(key)
            if on_duplicate == "error":
                raise ToolError(f"duplicate key: {key}")
            if on_duplicate == "first":
                continue
            if on_duplicate == "list":
                existing = values[key]
                values[key] = existing + [value] if isinstance(existing, list) \
                    else [existing, value]
                continue
        values[key] = value
        if len(values) > 500:
            raise ToolError("too many keys (max 500)")
    return {"values": values, "count": len(values), "duplicates": duplicates}


def _list_dedupe(args: dict) -> dict:
    values = _list(args, "values", allow_empty=True)
    _check_json_value(values)
    seen: set[str] = set()
    kept = []
    for value in values:
        marker = json.dumps(value, ensure_ascii=False, sort_keys=True)
        if marker not in seen:
            seen.add(marker)
            kept.append(value)
    return {"values": kept, "count": len(kept),
            "removed": len(values) - len(kept)}


def _frequency_table(args: dict) -> dict:
    values = _list(args, "values")
    _check_json_value(values)
    counter: Counter = Counter()
    originals: dict[str, object] = {}
    for value in values:
        marker = json.dumps(value, ensure_ascii=False, sort_keys=True)
        counter[marker] += 1
        originals.setdefault(marker, value)
    table = [{"value": originals[marker], "count": count,
              "percent": _clean(count / len(values) * 100)}
             for marker, count in counter.most_common(100)]
    return {"total": len(values), "unique": len(counter), "table": table}


# --------------------------------------------------------------------------
# Mathematics and finance tools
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


# --------------------------------------------------------------------------
# Unit and colour conversions
# --------------------------------------------------------------------------

_MASS = {"mg": 0.001, "g": 1.0, "kg": 1_000.0, "t": 1_000_000.0,
         "oz": 28.349523125, "lb": 453.59237, "st": 6_350.29318}
_VOLUME = {"ml": 0.001, "l": 1.0, "m3": 1_000.0, "cm3": 0.001,
           "gal_us": 3.785411784, "gal_uk": 4.54609, "cup": 0.2365882365,
           "tbsp": 0.0147867648, "tsp": 0.00492892159, "fl_oz": 0.0295735296}
_AREA = {"mm2": 1e-6, "cm2": 1e-4, "m2": 1.0, "km2": 1e6, "ha": 10_000.0,
         "acre": 4_046.8564224, "ft2": 0.09290304, "in2": 0.00064516,
         "mi2": 2_589_988.110336}
_SPEED = {"mps": 1.0, "kmh": 1 / 3.6, "mph": 0.44704, "knot": 0.514444444,
          "ftps": 0.3048}
_DATA_SIZE = {"bit": 0.125, "byte": 1.0, "kb": 1e3, "mb": 1e6, "gb": 1e9,
              "tb": 1e12, "pb": 1e15, "kib": 1_024.0, "mib": 1_024.0 ** 2,
              "gib": 1_024.0 ** 3, "tib": 1_024.0 ** 4}
_TIME = {"ms": 0.001, "s": 1.0, "min": 60.0, "h": 3_600.0,
         "day": 86_400.0, "week": 604_800.0, "year": 31_557_600.0}
_PRESSURE = {"pa": 1.0, "kpa": 1_000.0, "bar": 100_000.0,
             "atm": 101_325.0, "psi": 6_894.757293168, "mmhg": 133.322387415}
_ENERGY = {"j": 1.0, "kj": 1_000.0, "cal": 4.184, "kcal": 4_184.0,
           "wh": 3_600.0, "kwh": 3_600_000.0}
_ANGLE = {"deg": 1.0, "rad": 180 / math.pi, "grad": 0.9, "turn": 360.0}


def _mass_convert(args: dict) -> dict:
    return _convert(args, _MASS)


def _volume_convert(args: dict) -> dict:
    return _convert(args, _VOLUME)


def _area_convert(args: dict) -> dict:
    return _convert(args, _AREA)


def _speed_convert(args: dict) -> dict:
    return _convert(args, _SPEED)


def _data_size_convert(args: dict) -> dict:
    return _convert(args, _DATA_SIZE)


def _time_convert(args: dict) -> dict:
    return _convert(args, _TIME)


def _pressure_convert(args: dict) -> dict:
    return _convert(args, _PRESSURE)


def _energy_convert(args: dict) -> dict:
    return _convert(args, _ENERGY)


def _angle_convert(args: dict) -> dict:
    return _convert(args, _ANGLE, nonnegative=False)


def _rgb_to_hsl(red: int, green: int, blue: int) -> dict:
    r, g, b = red / 255, green / 255, blue / 255
    high, low = max(r, g, b), min(r, g, b)
    lightness = (high + low) / 2
    if high == low:
        hue = saturation = 0.0
    else:
        delta = high - low
        saturation = delta / (2 - high - low) if lightness > 0.5 \
            else delta / (high + low)
        if high == r:
            hue = ((g - b) / delta) % 6
        elif high == g:
            hue = (b - r) / delta + 2
        else:
            hue = (r - g) / delta + 4
        hue *= 60
    return {"h": _clean(hue), "s": _clean(saturation * 100),
            "l": _clean(lightness * 100)}


def _hsl_to_rgb(hue: float, saturation: float, lightness: float):
    h = (hue % 360) / 360
    s, light = saturation / 100, lightness / 100
    if s == 0:
        grey = round(light * 255)
        return grey, grey, grey

    q = light * (1 + s) if light < 0.5 else light + s - light * s
    p = 2 * light - q

    def convert(offset):
        value = (h + offset) % 1
        if value < 1 / 6:
            return p + (q - p) * 6 * value
        if value < 1 / 2:
            return q
        if value < 2 / 3:
            return p + (q - p) * (2 / 3 - value) * 6
        return p

    return tuple(round(convert(offset) * 255)
                 for offset in (1 / 3, 0, -1 / 3))


def _color_convert(args: dict) -> dict:
    if "hex" in args:
        raw = _text(args, "hex", max_chars=16, strip=True).lstrip("#")
        if re.fullmatch(r"[0-9a-fA-F]{3}", raw):
            raw = "".join(char * 2 for char in raw)
        if not re.fullmatch(r"[0-9a-fA-F]{6}", raw):
            raise ToolError("hex must look like #RRGGBB or #RGB")
        red, green, blue = (int(raw[i:i + 2], 16) for i in (0, 2, 4))
    elif "rgb" in args:
        rgb = args["rgb"]
        if isinstance(rgb, dict):
            values = [_integer(rgb, key, minimum=0, maximum=255)
                      for key in ("r", "g", "b")]
        elif isinstance(rgb, list) and len(rgb) == 3:
            values = [_integer({"v": v}, "v", minimum=0, maximum=255)
                      for v in rgb]
        else:
            raise ToolError("rgb must be [r, g, b] or {r, g, b}")
        red, green, blue = values
    elif "hsl" in args:
        hsl = args["hsl"]
        if isinstance(hsl, dict):
            hue = _number(hsl, "h", minimum=0, maximum=360)
            saturation = _number(hsl, "s", minimum=0, maximum=100)
            lightness = _number(hsl, "l", minimum=0, maximum=100)
        elif isinstance(hsl, list) and len(hsl) == 3:
            hue, saturation, lightness = (
                _number({"v": hsl[0]}, "v", minimum=0, maximum=360),
                _number({"v": hsl[1]}, "v", minimum=0, maximum=100),
                _number({"v": hsl[2]}, "v", minimum=0, maximum=100))
        else:
            raise ToolError("hsl must be [h, s, l] or {h, s, l}")
        red, green, blue = _hsl_to_rgb(hue, saturation, lightness)
    else:
        raise ToolError("pass one of hex, rgb or hsl")
    return {"hex": f"#{red:02X}{green:02X}{blue:02X}",
            "rgb": {"r": red, "g": green, "b": blue},
            "hsl": _rgb_to_hsl(red, green, blue),
            "css_rgb": f"rgb({red}, {green}, {blue})"}


# --------------------------------------------------------------------------
# Date and time tools
# --------------------------------------------------------------------------

_WEEKDAYS_EN = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
                "Saturday", "Sunday")
_WEEKDAYS_AR = ("الاثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة",
                "السبت", "الأحد")
_MONTHS_AR = ("يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو",
              "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر")


def _weekday(args: dict) -> dict:
    day = _date_arg(args)
    return {"date": day.isoformat(), "weekday": _WEEKDAYS_EN[day.weekday()],
            "weekday_arabic": _WEEKDAYS_AR[day.weekday()],
            "iso_weekday": day.isoweekday(),
            "is_weekend_sat_sun": day.weekday() >= 5,
            "is_weekend_fri_sat": day.weekday() in (4, 5)}


def _weekend_days(args: dict) -> set[int]:
    raw = args.get("weekend", [5, 6])
    if not isinstance(raw, list) or len(raw) > 7:
        raise ToolError("weekend must be a list of weekday numbers (0=Mon..6=Sun)")
    days = {_integer({"v": value}, "v", minimum=0, maximum=6) for value in raw}
    if len(days) == 7:
        raise ToolError("weekend cannot cover every day")
    return days


def _holidays(args: dict) -> set[date]:
    raw = args.get("holidays", [])
    if not isinstance(raw, list) or len(raw) > 1_000:
        raise ToolError("holidays must be a list of YYYY-MM-DD dates")
    return {_parse_date(value, "holidays[]") for value in raw}


def _business_days(args: dict) -> dict:
    start, end = _date_arg(args, "start"), _date_arg(args, "end")
    if end < start:
        raise ToolError("end must not be before start")
    total = (end - start).days + 1
    if total > 36_600:
        raise ToolError("date range is too large")
    weekend, holidays = _weekend_days(args), _holidays(args)
    inclusive = _boolean(args, "inclusive", True)
    last = end if inclusive else end - timedelta(days=1)
    business = weekend_count = holiday_count = 0
    current = start
    while current <= last:
        if current in holidays:
            holiday_count += 1
        elif current.weekday() in weekend:
            weekend_count += 1
        else:
            business += 1
        current += timedelta(days=1)
    return {"business_days": business, "total_days": total,
            "weekend_days": weekend_count, "holiday_days": holiday_count,
            "inclusive": inclusive}


def _add_business_days(args: dict) -> dict:
    start = _date_arg(args)
    days = _integer(args, "days", minimum=-10_000, maximum=10_000)
    weekend, holidays = _weekend_days(args), _holidays(args)
    step = 1 if days >= 0 else -1
    remaining, current = abs(days), start
    try:
        while remaining:
            current += timedelta(days=step)
            if current.weekday() not in weekend and current not in holidays:
                remaining -= 1
    except OverflowError as exc:
        raise ToolError("resulting date is out of range") from exc
    return {"date": current.isoformat(),
            "weekday": _WEEKDAYS_EN[current.weekday()]}


def _birthday_in_year(birth: date, year: int) -> date:
    try:
        return birth.replace(year=year)
    except ValueError:  # 29 February in a non-leap year
        return date(year, 2, 28)


def _age_calculate(args: dict) -> dict:
    birth = _date_arg(args, "birth_date")
    on = _date_arg(args, "on_date") if "on_date" in args \
        else datetime.now(UTC).date()
    if birth > on:
        raise ToolError("birth_date must not be in the future")
    years = on.year - birth.year
    if _birthday_in_year(birth, on.year) > on:
        years -= 1
    anchor = _birthday_in_year(birth, birth.year + years)
    months = 0
    while True:
        month_index = anchor.month - 1 + months + 1
        year = anchor.year + month_index // 12
        month = month_index % 12 + 1
        day = min(anchor.day, calendar.monthrange(year, month)[1])
        if date(year, month, day) > on:
            break
        months += 1
    month_index = anchor.month - 1 + months
    year = anchor.year + month_index // 12
    month = month_index % 12 + 1
    day = min(anchor.day, calendar.monthrange(year, month)[1])
    days = (on - date(year, month, day)).days
    next_birthday = _birthday_in_year(birth, on.year)
    if next_birthday < on:
        next_birthday = _birthday_in_year(birth, on.year + 1)
    return {"years": years, "months": months, "days": days,
            "total_days": (on - birth).days,
            "next_birthday": next_birthday.isoformat(),
            "days_until_birthday": (next_birthday - on).days}


def _date_info(args: dict) -> dict:
    day = _date_arg(args)
    iso = day.isocalendar()
    return {"date": day.isoformat(), "weekday": _WEEKDAYS_EN[day.weekday()],
            "weekday_arabic": _WEEKDAYS_AR[day.weekday()],
            "day_of_year": day.timetuple().tm_yday,
            "days_in_month": calendar.monthrange(day.year, day.month)[1],
            "days_in_year": 366 if calendar.isleap(day.year) else 365,
            "is_leap_year": calendar.isleap(day.year),
            "quarter": (day.month - 1) // 3 + 1,
            "month": calendar.month_name[day.month],
            "month_arabic": _MONTHS_AR[day.month - 1],
            "iso_year": iso.year, "iso_week": iso.week,
            "iso_weekday": iso.weekday}


def _date_diff(args: dict) -> dict:
    start, end = _date_arg(args, "start"), _date_arg(args, "end")
    if end < start:
        start, end, sign = end, start, -1
    else:
        sign = 1
    age = _age_calculate({"birth_date": start.isoformat(),
                          "on_date": end.isoformat()})
    return {"years": sign * age["years"], "months": sign * age["months"],
            "days": sign * age["days"],
            "total_days": sign * (end - start).days,
            "total_weeks": _clean(sign * (end - start).days / 7)}


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, KeyError) as exc:
        raise ToolError(f"unknown timezone: {name}") from exc


def _timezone_convert(args: dict) -> dict:
    moment = _parse_datetime(args.get("datetime"))
    from_zone = _text(args, "from_zone", max_chars=64, strip=True) \
        if "from_zone" in args else "UTC"
    to_zone = _text(args, "to_zone", max_chars=64, strip=True)
    source, target = _zone(from_zone), _zone(to_zone)
    ambiguous = nonexistent = False
    if moment.tzinfo is None:
        first = moment.replace(tzinfo=source, fold=0)
        second = moment.replace(tzinfo=source, fold=1)
        ambiguous = first.utcoffset() != second.utcoffset()
        round_trip = first.astimezone(UTC).astimezone(source)
        nonexistent = round_trip.replace(tzinfo=None) != moment
        aware = first
    else:
        aware = moment
    converted = aware.astimezone(target)
    return {"input": aware.isoformat(), "output": converted.isoformat(),
            "from_zone": from_zone, "to_zone": to_zone,
            "utc": aware.astimezone(UTC).isoformat(),
            "offset": converted.strftime("%z"),
            "abbreviation": converted.tzname(),
            "ambiguous_local_time": ambiguous,
            "nonexistent_local_time": nonexistent}


def _timestamp_convert(args: dict) -> dict:
    if "timestamp" in args:
        stamp = _number(args, "timestamp", minimum=-62_167_219_200,
                        maximum=253_402_300_799)
        unit = _choice(args, "unit", {"seconds", "milliseconds"},
                       default="seconds")
        seconds = stamp / 1_000 if unit == "milliseconds" else stamp
        try:
            moment = datetime.fromtimestamp(seconds, tz=UTC)
        except (OverflowError, OSError, ValueError) as exc:
            raise ToolError("timestamp is out of range") from exc
        result = {"utc": moment.isoformat(), "epoch_seconds": _clean(seconds),
                  "epoch_milliseconds": int(seconds * 1_000)}
        if "zone" in args:
            zone_name = _text(args, "zone", max_chars=64, strip=True)
            result["zoned"] = moment.astimezone(_zone(zone_name)).isoformat()
            result["zone"] = zone_name
        return result
    moment = _parse_datetime(args.get("datetime"))
    if moment.tzinfo is None:
        zone_name = _text(args, "zone", max_chars=64, strip=True) \
            if "zone" in args else "UTC"
        moment = moment.replace(tzinfo=_zone(zone_name))
    seconds = moment.timestamp()
    return {"utc": moment.astimezone(UTC).isoformat(),
            "epoch_seconds": _clean(seconds),
            "epoch_milliseconds": int(seconds * 1_000)}


def _calendar_month(args: dict) -> dict:
    year = _integer(args, "year", minimum=1, maximum=9_999)
    month = _integer(args, "month", minimum=1, maximum=12)
    first_weekday = _integer(args, "first_weekday", default=0,
                             minimum=0, maximum=6)
    weeks = calendar.Calendar(firstweekday=first_weekday).monthdayscalendar(
        year, month)
    return {"year": year, "month": month,
            "month_name": calendar.month_name[month],
            "month_arabic": _MONTHS_AR[month - 1],
            "days_in_month": calendar.monthrange(year, month)[1],
            "weeks": weeks}


# --------------------------------------------------------------------------
# Validators (return valid=false instead of raising for bad user input)
# --------------------------------------------------------------------------

def _validate_ip(args: dict) -> dict:
    raw = _text(args, "ip", max_chars=64, strip=True)
    try:
        address = ipaddress.ip_address(raw)
    except ValueError:
        return {"valid": False, "ip": raw, "error": "not a valid IP address"}
    return {"valid": True, "ip": str(address), "version": address.version,
            "compressed": address.compressed, "exploded": address.exploded,
            "is_private": address.is_private, "is_global": address.is_global,
            "is_loopback": address.is_loopback,
            "is_link_local": address.is_link_local,
            "is_multicast": address.is_multicast,
            "is_reserved": address.is_reserved,
            "is_unspecified": address.is_unspecified,
            "reverse_pointer": address.reverse_pointer}


def _validate_url(args: dict) -> dict:
    raw = _text(args, "url", max_chars=2_048, strip=True)
    errors: list[str] = []
    if any(char.isspace() for char in raw):
        errors.append("url contains whitespace")
    try:
        parsed = urlparse(raw)
        port = parsed.port  # raises for an out-of-range/invalid port
    except ValueError:
        return {"valid": False, "url": raw, "errors": ["url cannot be parsed"]}
    allowed = args.get("allowed_schemes", ["http", "https"])
    if not isinstance(allowed, list) or not allowed or \
            not all(isinstance(item, str) for item in allowed):
        raise ToolError("allowed_schemes must be a non-empty list of strings")
    allowed = {item.lower() for item in allowed}
    if parsed.scheme.lower() not in allowed:
        errors.append(f"scheme must be one of: {', '.join(sorted(allowed))}")
    host = parsed.hostname
    if not host:
        errors.append("url has no host")
        host = ""
    is_ip = False
    if host:
        try:
            ipaddress.ip_address(host)
            is_ip = True
        except ValueError:
            try:
                host.encode("idna")
            except (UnicodeError, ValueError):
                errors.append("host is not a valid domain or IP address")
            if "_" in host or ".." in host or host.startswith((".", "-")):
                errors.append("host contains invalid characters")
    safe_url = re.sub(r"(://[^/@:]+):[^/@]*@", r"\1:***@", raw)
    return {"valid": not errors, "url": safe_url, "errors": errors,
            "scheme": parsed.scheme.lower(), "host": host, "port": port,
            "path": parsed.path, "query": parsed.query,
            "fragment": parsed.fragment, "is_ip_host": is_ip,
            "has_credentials": bool(parsed.username or parsed.password)}


def _validate_email(args: dict) -> dict:
    raw = _text(args, "email", max_chars=320, strip=True)
    errors: list[str] = []
    if len(raw) > 254:
        errors.append("email is longer than 254 characters")
    match = re.fullmatch(r"([^@\s]+)@([^@\s]+)", raw)
    if not match:
        return {"valid": False, "email": raw,
                "errors": errors + ["email must contain exactly one @"]}
    local, domain = match.groups()
    if len(local) > 64:
        errors.append("local part is longer than 64 characters")
    if not re.fullmatch(r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~.-]+", local) \
            or local.startswith(".") or local.endswith(".") or ".." in local:
        errors.append("local part contains invalid characters")
    labels = domain.split(".")
    if len(labels) < 2:
        errors.append("domain needs a top-level domain")
    for label in labels:
        if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?",
                            label):
            errors.append(f"invalid domain label: {label}")
            break
    if labels and not re.fullmatch(r"[A-Za-z]{2,63}", labels[-1]):
        errors.append("top-level domain must be at least two letters")
    try:
        ascii_domain = domain.encode("idna").decode("ascii").lower()
    except (UnicodeError, ValueError):
        ascii_domain = domain.lower()
        errors.append("domain cannot be IDNA-encoded")
    return {"valid": not errors, "email": raw, "errors": errors,
            "local": local, "domain": ascii_domain,
            "normalized": f"{local}@{ascii_domain}",
            "plus_tag": local.split("+", 1)[1] if "+" in local else None}


def _validate_uuid(args: dict) -> dict:
    raw = _text(args, "uuid", max_chars=64, strip=True)
    try:
        value = uuid.UUID(raw)
    except (ValueError, AttributeError, TypeError):
        return {"valid": False, "uuid": raw, "error": "not a valid UUID"}
    return {"valid": True, "uuid": str(value), "hex": value.hex,
            "urn": value.urn, "version": value.version,
            "variant": value.variant, "is_nil": value.int == 0}


def _validate_phone(args: dict) -> dict:
    raw = _text(args, "phone", max_chars=32, strip=True)
    cleaned = re.sub(r"[\s\-().]", "", raw)
    valid = bool(re.fullmatch(r"\+[1-9]\d{6,14}", cleaned))
    return {"valid": valid, "phone": raw,
            "normalized_e164": cleaned if valid else None,
            "digits": len(cleaned.lstrip("+")) if cleaned else 0,
            "note": "E.164 shape only; this does not prove the number exists"}


def _validate_mac(args: dict) -> dict:
    raw = _text(args, "mac", max_chars=32, strip=True)
    compact = re.sub(r"[:\-.]", "", raw)
    if not re.fullmatch(r"[0-9a-fA-F]{12}", compact):
        return {"valid": False, "mac": raw,
                "error": "MAC address needs 12 hexadecimal digits"}
    compact = compact.upper()
    normalized = ":".join(compact[i:i + 2] for i in range(0, 12, 2))
    first_octet = int(compact[:2], 16)
    return {"valid": True, "mac": normalized, "oui": normalized[:8],
            "is_multicast": bool(first_octet & 1),
            "is_locally_administered": bool(first_octet & 2),
            "is_broadcast": compact == "F" * 12}


_IBAN_LENGTHS = {"EG": 29, "SA": 24, "AE": 23, "GB": 22, "DE": 22, "FR": 27,
                 "IT": 27, "ES": 24, "NL": 18, "CH": 21, "QA": 29, "KW": 30,
                 "BH": 22, "OM": 23, "JO": 30, "MA": 28, "TN": 24, "DZ": 24}


def _validate_iban(args: dict) -> dict:
    raw = _text(args, "iban", max_chars=64, strip=True)
    compact = re.sub(r"\s+", "", raw).upper()
    errors: list[str] = []
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{11,30}", compact):
        errors.append("IBAN shape is invalid")
    country = compact[:2]
    expected = _IBAN_LENGTHS.get(country)
    if expected is not None and len(compact) != expected:
        errors.append(f"{country} IBANs are {expected} characters")
    if not errors:
        rearranged = compact[4:] + compact[:4]
        numeric = "".join(str(int(char, 36)) if char.isalpha() else char
                          for char in rearranged)
        if int(numeric) % 97 != 1:
            errors.append("IBAN checksum (mod-97) failed")
    return {"valid": not errors, "iban": compact, "errors": errors,
            "country": country if len(compact) >= 2 else None,
            "length": len(compact),
            "formatted": " ".join(compact[i:i + 4]
                                   for i in range(0, len(compact), 4))}


def _validate_isbn(args: dict) -> dict:
    raw = _text(args, "isbn", max_chars=32, strip=True)
    compact = re.sub(r"[\s-]", "", raw).upper()
    if re.fullmatch(r"\d{9}[\dX]", compact):
        total = sum((10 - i) * (10 if char == "X" else int(char))
                    for i, char in enumerate(compact))
        return {"valid": total % 11 == 0, "isbn": compact, "type": "ISBN-10"}
    if re.fullmatch(r"\d{13}", compact):
        total = sum(int(char) * (1 if i % 2 == 0 else 3)
                    for i, char in enumerate(compact))
        prefix_ok = compact.startswith(("978", "979"))
        return {"valid": total % 10 == 0 and prefix_ok, "isbn": compact,
                "type": "ISBN-13"}
    return {"valid": False, "isbn": compact,
            "error": "ISBN must be 10 or 13 characters"}


def _validate_domain(args: dict) -> dict:
    raw = _text(args, "domain", max_chars=320, strip=True).rstrip(".")
    errors: list[str] = []
    if len(raw) > 253:
        errors.append("domain is longer than 253 characters")
    labels = raw.split(".")
    if len(labels) < 2:
        errors.append("domain needs at least two labels")
    for label in labels:
        if not label or len(label) > 63:
            errors.append("each label must be 1-63 characters")
            break
        try:
            ascii_label = label.encode("idna").decode("ascii")
        except (UnicodeError, ValueError):
            errors.append(f"label cannot be IDNA-encoded: {label}")
            break
        if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?",
                            ascii_label):
            errors.append(f"invalid label: {label}")
            break
    try:
        ascii_domain = raw.encode("idna").decode("ascii").lower()
    except (UnicodeError, ValueError):
        ascii_domain = raw.lower()
    return {"valid": not errors, "domain": raw, "errors": errors,
            "ascii_domain": ascii_domain, "labels": labels,
            "tld": labels[-1].lower() if labels else None}


# --------------------------------------------------------------------------
# Registry
# --------------------------------------------------------------------------

TOOLS: dict[str, Tool] = {
    tool.name: tool
    for tool in [
        _tool("calc", "Safe arithmetic calculator", "tools.calc", _calc,
              "math", {"expression": "7*6+2"}),
        _tool("text_stats", "Count characters, words, lines and sentences",
              "tools.text", _text_stats, "text", {"text": "سلام بالعالم"}),
        _tool("json_validate", "Validate a JSON document", "tools.json",
              _json_validate, "data", {"json": "{\"a\": 1}"}),
        _tool("sha256", "SHA-256 fingerprint of text", "tools.hash", _sha256,
              "security", {"text": "nova"}),
        _tool("utc_now", "Current UTC time", "tools.time", _utc_now,
              "date", {}),
        _tool("echo", "Echo text back", "tools.echo", _echo,
              "text", {"text": "hello"}),
        _tool("slugify", "Turn text into a URL slug", "tools.text", _slugify,
              "text", {"text": "Hello NOVA World!"}),
        _tool("word_frequency", "Most frequent words in text", "tools.text",
              _word_frequency, "text", {"text": "nova nova executor"}),
        _tool("extract_links", "Extract URLs and emails from text",
              "tools.text", _extract_links, "text",
              {"text": "see https://example.com or a@example.com"}),
        _tool("base64_encode", "Encode text as base64", "tools.encoding",
              _base64_encode, "encoding", {"text": "سلام"}),
        _tool("base64_decode", "Decode base64 text", "tools.encoding",
              _base64_decode, "encoding", {"base64": "c2FsYW0="}),
        _tool("url_encode", "Percent-encode text for a URL", "tools.encoding",
              _url_encode, "encoding", {"text": "a b&c"}),
        _tool("url_decode", "Decode percent-encoded text", "tools.encoding",
              _url_decode, "encoding", {"text": "a%20b%26c"}),
        _tool("temperature_convert", "Convert Celsius/Fahrenheit/Kelvin",
              "tools.convert", _temperature, "convert",
              {"value": 100, "from": "c"}),
        _tool("length_convert", "Convert length units (mm/cm/m/km/in/ft/yd/mi)",
              "tools.convert", _length_convert, "convert",
              {"value": 1, "from": "km", "to": "m"}),
        _tool("date_add", "Add days to a date", "tools.date", _date_add,
              "date", {"date": "2026-12-16", "days": 9}),
        _tool("days_between", "Days between two dates", "tools.date",
              _days_between, "date",
              {"start": "2026-12-16", "end": "2026-12-25"}),
        _tool("csv_to_json", "Parse CSV text into rows", "tools.data",
              _csv_to_json, "data", {"csv": "a,b\n1,2"}),
        _tool("json_format", "Pretty-print JSON", "tools.data", _json_format,
              "data", {"json": "{\"b\":2,\"a\":1}"}),
        _tool("uuid_generate", "Generate random UUIDs", "tools.id",
              _uuid_generate, "security", {"count": 2}),
        _tool("password_strength", "Score password strength locally",
              "tools.security", _password_strength, "security",
              {"password": "example-only-password-2026!"}),
        _tool("random_token", "Generate a secure random token",
              "tools.security", _random_token, "security", {"length": 32}),
        _tool("number_stats", "Statistics for a list of numbers", "tools.data",
              _number_stats, "math", {"numbers": [1, 2, 3, 4]}),
        # Arabic / text
        _tool("arabic_normalize",
              "Normalise Arabic text for search (alef, ya, ta marbuta, hamza)",
              "tools.text", _arabic_normalize, "arabic",
              {"text": "الإسكندريةُ جميلةٌ"}),
        _tool("arabic_strip_diacritics",
              "Remove Arabic diacritics (تشكيل) and tatweel (تطويل)",
              "tools.text", _arabic_strip_diacritics, "arabic",
              {"text": "السَّلَامُ عَلَيْكُم"}),
        _tool("arabic_digits_convert",
              "Convert between Arabic-Indic, Eastern and Western digits",
              "tools.text", _arabic_digits_convert, "arabic",
              {"text": "سنة ٢٠٢٦", "direction": "to_western"}),
        _tool("extract_hashtags_mentions", "Extract #hashtags and @mentions",
              "tools.text", _extract_hashtags_mentions, "text",
              {"text": "أهلاً @nova #برمجة #python"}),
        _tool("split_sentences", "Split Arabic/English text into sentences",
              "tools.text", _split_sentences, "text",
              {"text": "أهلاً بك. كيف حالك؟ Fine, thanks!"}),
        _tool("reading_time", "Estimate reading time for a text",
              "tools.text", _reading_time, "text",
              {"text": " ".join(["كلمة"] * 180)}),
        _tool("sort_lines", "Sort lines (natural/numeric aware)",
              "tools.text", _sort_lines, "text",
              {"text": "item10\nitem2\nitem1", "numeric": True}),
        _tool("dedupe_lines", "Remove duplicate lines, keeping first order",
              "tools.text", _dedupe_lines, "text",
              {"text": "a\nb\na"}),
        _tool("text_similarity", "Compare two texts (Jaccard + sequence ratio)",
              "tools.text", _text_similarity, "text",
              {"text": "the quick fox", "other": "the slow fox"}),
        _tool("count_occurrences", "Count substring occurrences",
              "tools.text", _count_occurrences, "text",
              {"text": "aaaa", "needle": "aa", "overlapping": True}),
        _tool("replace_text", "Replace text with an occurrence count",
              "tools.text", _replace_text, "text",
              {"text": "hello world", "find": "world", "replacement": "nova"}),
        _tool("extract_numbers", "Extract numbers (incl. Arabic digits)",
              "tools.text", _extract_numbers, "text",
              {"text": "السعر ١٢٣٫٤٥ و ٧"}),
        _tool("case_convert", "Convert case (upper/title/snake/camel/...)",
              "tools.text", _case_convert, "text",
              {"text": "hello nova world", "mode": "snake"}),
        _tool("wrap_text", "Wrap text to a line width", "tools.text",
              _wrap_text, "text", {"text": "word " * 30, "width": 40}),
        # Data
        _tool("json_flatten", "Flatten nested JSON into dotted keys",
              "tools.data", _json_flatten, "data",
              {"data": {"user": {"name": "nova", "tags": ["a", "b"]}}}),
        _tool("json_keys", "List JSON paths, leaf paths and value types",
              "tools.data", _json_keys, "data",
              {"data": {"a": [1, {"b": True}]}}),
        _tool("json_pick", "Pick values from JSON by dotted path",
              "tools.data", _json_pick, "data",
              {"data": {"a": {"b": [10, 20]}}, "paths": ["a.b[1]"]}),
        _tool("csv_stats", "Per-column CSV statistics", "tools.data",
              _csv_stats, "data", {"csv": "name,score\na,10\nb,20\nc,"}),
        _tool("markdown_table", "Build a markdown table from rows",
              "tools.data", _markdown_table, "data",
              {"rows": [{"name": "nova", "score": 10}]}),
        _tool("csv_to_markdown", "Convert CSV text to a markdown table",
              "tools.data", _csv_to_markdown, "data",
              {"csv": "a,b\n1,2"}),
        _tool("json_to_csv", "Convert a list of objects to CSV",
              "tools.data", _json_to_csv, "data",
              {"rows": [{"a": 1, "b": 2}, {"a": 3}]}),
        _tool("key_value_parse", "Parse key=value lines into an object",
              "tools.data", _key_value_parse, "data",
              {"text": "host=example.com\nport=443"}),
        _tool("list_dedupe", "Remove duplicate values from a list",
              "tools.data", _list_dedupe, "data",
              {"values": [1, 2, 2, 3]}),
        _tool("frequency_table", "Value frequencies and percentages",
              "tools.data", _frequency_table, "data",
              {"values": ["a", "b", "a"]}),
        # Math / finance
        _tool("percentage", "Percent of / what percent / percent change",
              "tools.math", _percentage, "math",
              {"mode": "percent_change", "old": 80, "new": 100}),
        _tool("compound_interest", "Compound interest with contributions",
              "tools.math", _compound_interest, "finance",
              {"principal": 1000, "annual_rate_percent": 10, "years": 2,
               "compounds_per_year": 1}),
        _tool("loan_payment", "Monthly loan payment and total interest",
              "tools.math", _loan_payment, "finance",
              {"principal": 12000, "annual_rate_percent": 0, "months": 12}),
        _tool("bmi", "Body mass index and healthy weight range",
              "tools.math", _bmi, "health",
              {"weight_kg": 70, "height": 175, "height_unit": "cm"}),
        _tool("is_prime", "Test whether a number is prime", "tools.math",
              _is_prime, "math", {"number": 97}),
        _tool("prime_factors", "Prime factorisation", "tools.math",
              _prime_factors, "math", {"number": 360}),
        _tool("gcd_lcm", "Greatest common divisor and least common multiple",
              "tools.math", _gcd_lcm, "math", {"numbers": [12, 18, 30]}),
        _tool("fibonacci", "Fibonacci value or sequence", "tools.math",
              _fibonacci, "math", {"count": 8}),
        _tool("roman_convert", "Convert to/from Roman numerals",
              "tools.math", _roman_convert, "math", {"value": 2026}),
        _tool("base_convert", "Convert integers between bases 2-36",
              "tools.math", _base_convert, "math",
              {"value": "ff", "from_base": 16, "to_base": 2}),
        _tool("factorial", "Exact factorial", "tools.math", _factorial,
              "math", {"number": 20}),
        _tool("fraction_simplify", "Simplify a fraction", "tools.math",
              _fraction_simplify, "math",
              {"numerator": 18, "denominator": 24}),
        _tool("weighted_average", "Weighted average", "tools.math",
              _weighted_average, "math",
              {"values": [80, 90], "weights": [1, 3]}),
        _tool("quadratic_roots", "Solve a quadratic equation", "tools.math",
              _quadratic_roots, "math", {"a": 1, "b": -5, "c": 6}),
        _tool("circle_geometry", "Circle circumference and area",
              "tools.math", _circle_geometry, "math", {"radius": 7}),
        _tool("triangle_geometry", "Triangle area, angles and kind",
              "tools.math", _triangle_geometry, "math",
              {"sides": [3, 4, 5]}),
        _tool("discount_tax", "Price after discount and tax", "tools.math",
              _discount_tax, "finance",
              {"price": 100, "discount_percent": 20, "tax_percent": 14}),
        _tool("ratio_split", "Split an amount by ratios", "tools.math",
              _ratio_split, "math", {"amount": 100, "ratios": [1, 3]}),
        _tool("random_integer", "Secure random integers in a range",
              "tools.random", _random_integer, "math",
              {"min": 1, "max": 6, "count": 3}),
        _tool("random_choice", "Secure random choice from a list",
              "tools.random", _random_choice, "math",
              {"values": ["a", "b", "c"]}),
        # Conversions
        _tool("mass_convert", "Convert mass (mg/g/kg/t/oz/lb)",
              "tools.convert", _mass_convert, "convert",
              {"value": 1, "from": "kg", "to": "lb"}),
        _tool("volume_convert", "Convert volume (ml/l/m3/gal/cup)",
              "tools.convert", _volume_convert, "convert",
              {"value": 1, "from": "l", "to": "ml"}),
        _tool("area_convert", "Convert area (m2/km2/ha/acre/ft2)",
              "tools.convert", _area_convert, "convert",
              {"value": 1, "from": "ha", "to": "m2"}),
        _tool("speed_convert", "Convert speed (mps/kmh/mph/knot)",
              "tools.convert", _speed_convert, "convert",
              {"value": 100, "from": "kmh", "to": "mps"}),
        _tool("data_size_convert", "Convert data sizes (byte/kb/mb/kib/mib)",
              "tools.convert", _data_size_convert, "convert",
              {"value": 1, "from": "mib", "to": "byte"}),
        _tool("time_convert", "Convert durations (ms/s/min/h/day/week/year)",
              "tools.convert", _time_convert, "convert",
              {"value": 2, "from": "h", "to": "min"}),
        _tool("pressure_convert", "Convert pressure (pa/kpa/bar/atm/psi)",
              "tools.convert", _pressure_convert, "convert",
              {"value": 1, "from": "atm", "to": "kpa"}),
        _tool("energy_convert", "Convert energy (j/kj/cal/kcal/wh/kwh)",
              "tools.convert", _energy_convert, "convert",
              {"value": 1, "from": "kwh", "to": "j"}),
        _tool("angle_convert", "Convert angles (deg/rad/grad/turn)",
              "tools.convert", _angle_convert, "convert",
              {"value": 180, "from": "deg", "to": "rad"}),
        _tool("color_convert", "Convert colours between hex, RGB and HSL",
              "tools.convert", _color_convert, "convert",
              {"hex": "#FF8000"}),
        # Dates
        _tool("weekday", "Weekday of a date (English and Arabic)",
              "tools.date", _weekday, "date", {"date": "2026-12-16"}),
        _tool("business_days", "Count business days between dates",
              "tools.date", _business_days, "date",
              {"start": "2026-12-14", "end": "2026-12-20"}),
        _tool("add_business_days", "Add business days to a date",
              "tools.date", _add_business_days, "date",
              {"date": "2026-12-18", "days": 1}),
        _tool("age_calculate", "Age in years/months/days and next birthday",
              "tools.date", _age_calculate, "date",
              {"birth_date": "2000-06-15", "on_date": "2026-12-16"}),
        _tool("date_info", "Day of year, ISO week, quarter, leap year",
              "tools.date", _date_info, "date", {"date": "2026-12-16"}),
        _tool("date_diff", "Difference between dates in years/months/days",
              "tools.date", _date_diff, "date",
              {"start": "2024-02-29", "end": "2026-12-16"}),
        _tool("timezone_convert", "Convert a datetime between timezones",
              "tools.date", _timezone_convert, "date",
              {"datetime": "2026-12-16T12:00:00", "from_zone": "Europe/Rome",
               "to_zone": "Africa/Cairo"}),
        _tool("timestamp_convert", "Convert epoch timestamps and datetimes",
              "tools.date", _timestamp_convert, "date",
              {"timestamp": 0, "zone": "Europe/Rome"}),
        _tool("calendar_month", "Calendar weeks for a month", "tools.date",
              _calendar_month, "date", {"year": 2026, "month": 12}),
        # Validators
        _tool("validate_ip", "Validate an IPv4/IPv6 address",
              "tools.validate", _validate_ip, "validate",
              {"ip": "192.168.1.1"}),
        _tool("validate_url", "Validate and parse a URL", "tools.validate",
              _validate_url, "validate", {"url": "https://example.com/path"}),
        _tool("validate_email", "Validate email address syntax",
              "tools.validate", _validate_email, "validate",
              {"email": "user+tag@example.com"}),
        _tool("validate_uuid", "Validate a UUID and report version/variant",
              "tools.validate", _validate_uuid, "validate",
              {"uuid": "550e8400-e29b-41d4-a716-446655440000"}),
        _tool("validate_phone", "Validate E.164 phone number shape",
              "tools.validate", _validate_phone, "validate",
              {"phone": "+20 100 123 4567"}),
        _tool("validate_mac", "Validate and normalise a MAC address",
              "tools.validate", _validate_mac, "validate",
              {"mac": "aa-bb-cc-dd-ee-ff"}),
        _tool("validate_iban", "Validate an IBAN (mod-97 checksum)",
              "tools.validate", _validate_iban, "validate",
              {"iban": "DE89 3704 0044 0532 0130 00"}),
        _tool("validate_isbn", "Validate an ISBN-10/ISBN-13 checksum",
              "tools.validate", _validate_isbn, "validate",
              {"isbn": "978-3-16-148410-0"}),
        _tool("validate_domain", "Validate a domain name (IDNA aware)",
              "tools.validate", _validate_domain, "validate",
              {"domain": "example.com"}),
        # Outside world: high risk, approval required.
        Tool("http_get",
             "Fetch an allowlisted HTTPS URL (approval required)",
             "tools.integration.http_get", "high", True, _http_get,
             "integration", ({"url": "https://example.com"},)),
        Tool("browser_fetch",
             "Read an approved public page: title, text, links "
             "(approval required)",
             "tools.browser.fetch", "high", True, _browser_fetch,
             "integration", ({"url": "https://example.com"},)),
    ]
}


def list_tools() -> list[dict]:
    return [tool.public() for tool in TOOLS.values()]


def _check_args(args: dict) -> None:
    """Bound the whole argument object before any handler sees it."""
    stack = [(args, 0)]
    items = 0
    chars = 0
    while stack:
        value, depth = stack.pop()
        items += 1
        if items > MAX_ARGS_ITEMS or depth > MAX_ARGS_DEPTH:
            raise ToolError("args are too large or nested too deeply")
        if isinstance(value, dict):
            for key, child in value.items():
                if not isinstance(key, str):
                    raise ToolError("args keys must be strings")
                chars += len(key)
                stack.append((child, depth + 1))
        elif isinstance(value, (list, tuple)):
            stack.extend((child, depth + 1) for child in value)
        elif isinstance(value, str):
            chars += len(value)
        elif value is not None and not isinstance(value, (int, float, bool)):
            raise ToolError(f"unsupported argument type: {type(value).__name__}")
        if chars > MAX_ARGS_CHARS:
            raise ToolError("args are too large")


def run_tool(name: str, args: dict, approved: bool = False) -> dict:
    if not isinstance(name, str):
        raise ToolError("tool name must be a string")
    tool = TOOLS.get(name)
    if tool is None:
        raise ToolError(f"unknown tool: {name}")
    if tool.requires_approval and not approved:
        raise ToolApprovalRequired(f"tool {name} requires human approval")
    if not isinstance(args, dict):
        raise ToolError("args must be an object")
    _check_args(args)
    try:
        output = tool.handler(args)
    except ToolError:
        raise
    except (ValueError, OverflowError, ZeroDivisionError) as exc:
        raise ToolError(f"invalid arguments for {name}: {exc}") from exc
    if not isinstance(output, dict):
        raise ToolError(f"tool {name} returned an invalid result")
    return {"tool": tool.name, "permission": tool.permission, "output": output}
