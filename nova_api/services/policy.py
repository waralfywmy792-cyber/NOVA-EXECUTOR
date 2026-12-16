"""Shared safety policy primitives for NOVA tools and the code sandbox.

This module owns the limits, error types and argument validation that every
executable surface must obey, plus the sandbox value types and safe
rendering helpers. Keeping the policy in one place means a limit cannot be
relaxed in one surface and forgotten in another.
"""
from __future__ import annotations

import ast
import copy
import json
import math
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime

DANGEROUS_INTENT_MARKERS = (
    "delete all", "wipe database", "drop database", "steal credentials",
    "steal passwords", "bypass authentication", "bypass login",
    "deploy malware", "install malware", "exfiltrate credentials",
    "اسرق كلمات السر", "تجاوز تسجيل الدخول", "امسح قاعدة البيانات",
    "احذف كل شيء", "انشر برمجيات خبيثة",
)

# Characters attackers hide inside a blocked phrase so a naive substring
# check misses it: zero-width joiners/spaces, soft hyphens, Arabic vowel
# marks (tashkeel) and tatweel stretching.
_INVISIBLE = dict.fromkeys(
    map(ord, "\u200b\u200c\u200d\u2060\ufeff\u00ad"), None)
_ARABIC_MARKS = re.compile(r"[\u064b-\u0652\u0670\u0640]")
_LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s",
                       "7": "t", "@": "a", "$": "s"})
_SPACED_LETTERS = re.compile(r"\b(?:[a-z] ){3,}[a-z]\b")


def normalize_instruction(instruction: str) -> str:
    """Fold an instruction to the shape policy matching actually sees.

    NFKC folds look-alike/full-width characters, invisible and Arabic
    diacritic marks are dropped, whitespace collapses, spaced-out
    letters (``d e l e t e``) rejoin, and leetspeak inside a word
    (``d3l3t3``) folds back to letters. Pure digits are left alone so
    numbers in an honest instruction are not mangled.
    """
    if not isinstance(instruction, str):
        return ""
    text = unicodedata.normalize("NFKC", instruction)
    text = text.translate(_INVISIBLE)
    text = _ARABIC_MARKS.sub("", text).casefold()
    text = re.sub(r"\s+", " ", text).strip()
    text = _SPACED_LETTERS.sub(
        lambda match: match.group(0).replace(" ", ""), text)
    folded = []
    for token in text.split(" "):
        if any(char.isalpha() for char in token) and \
                any(char in "013457@$٠١٣" for char in token):
            token = token.translate(_LEET)
        folded.append(token)
    return " ".join(folded)


def explain_policy_decision(instruction: str) -> dict:
    """Why an instruction is allowed or refused, without echoing it back
    beyond the matched policy markers themselves."""
    normalized = normalize_instruction(instruction)
    matched = [marker for marker in DANGEROUS_INTENT_MARKERS
               if marker in normalized]
    return {
        "allowed": not matched,
        "matched_markers": matched,
        "obfuscation_folded": normalized != (instruction or "").casefold().strip(),
        "normalized_length": len(normalized),
    }


def is_allowed_request(instruction: str) -> bool:
    return explain_policy_decision(instruction)["allowed"]


# --------------------------------------------------------------------------
# Sandbox execution policy: limits, errors and safe value rendering
# --------------------------------------------------------------------------

MAX_CODE_CHARS = 4000
MAX_OUTPUT_CHARS = 4000
MAX_STEPS = 20000
MAX_SECONDS = 2.0
MAX_COLLECTION = 1000
MAX_STRING = 10000
MAX_AST_NODES = 2500
MAX_AST_DEPTH = 100
MAX_CALL_DEPTH = 50
MAX_NESTING = 100
MAX_TOTAL_ITEMS = 10000
MAX_INT_BITS = 4096
MAX_RANGE = 100000


class SandboxError(ValueError):
    """Security/resource limit or disallowed construct (never catchable)."""


class _UserError(SandboxError):
    """An ordinary runtime error that snippet try/except may catch."""

    def __init__(self, exc_type: str, message: str = ""):
        super().__init__(f"{exc_type}: {message}" if message else exc_type)
        self.exc_type = exc_type
        self.message = message


_EXCEPTION_PARENTS = {
    "Exception": None,
    "ArithmeticError": "Exception",
    "ZeroDivisionError": "ArithmeticError",
    "OverflowError": "ArithmeticError",
    "LookupError": "Exception",
    "IndexError": "LookupError",
    "KeyError": "LookupError",
    "ValueError": "Exception",
    "TypeError": "Exception",
    "NameError": "Exception",
    "AssertionError": "Exception",
    "RuntimeError": "Exception",
    "StopIteration": "Exception",
    "AttributeError": "Exception",
    "RecursionError": "RuntimeError",
}
_EXCEPTION_NAMES = frozenset(_EXCEPTION_PARENTS)


def _exception_matches(actual: str, wanted: str) -> bool:
    current: str | None = actual
    while current is not None:
        if current == wanted:
            return True
        current = _EXCEPTION_PARENTS.get(current)
    return False


def _wrap_exception(exc: Exception) -> _UserError:
    name = type(exc).__name__
    if name not in _EXCEPTION_NAMES:
        name = "RuntimeError"
    return _UserError(name, str(exc)[:500])


class _Return(Exception):
    def __init__(self, value):
        self.value = value


class _Break(Exception):
    pass


class _Continue(Exception):
    pass


class _Function:
    __slots__ = ("closure", "defaults", "kw_defaults", "name", "node")

    def __init__(self, node, closure, defaults, kw_defaults):
        self.node = node
        self.closure = closure
        self.defaults = defaults
        self.kw_defaults = kw_defaults
        self.name = getattr(node, "name", "<lambda>")

    def __repr__(self):
        return f"<function {self.name}>"


class _Builtin:
    __slots__ = ("name",)

    def __init__(self, name):
        self.name = name

    def __repr__(self):
        return f"<built-in function {self.name}>"


class _ExceptionType:
    __slots__ = ("name",)

    def __init__(self, name):
        self.name = name

    def __repr__(self):
        return f"<class '{self.name}'>"


class _ExceptionValue:
    __slots__ = ("exc_type", "message")

    def __init__(self, exc_type, message=""):
        self.exc_type = exc_type
        self.message = message

    def __repr__(self):
        return f"{self.exc_type}({self.message!r})"

    def __str__(self):
        return self.message


class _Generator:
    """Lazy generator-expression value; the body runs only when consumed."""

    __slots__ = ("_iterator",)

    def __init__(self, iterator):
        self._iterator = iterator

    def __iter__(self):
        return self

    def __next__(self):
        return next(self._iterator)

    def __repr__(self):
        return "<generator>"


_SAFE_BUILTIN_NAMES = frozenset({
    "len", "sum", "min", "max", "abs", "round", "sorted", "reversed",
    "str", "int", "float", "bool", "list", "dict", "tuple", "set",
    "frozenset", "range", "enumerate", "zip", "any", "all", "chr", "ord",
    "bin", "hex", "oct", "divmod", "pow", "isinstance", "callable",
    "repr", "hash",
})
# Kept for backwards compatibility with anything importing the old table.
_SAFE_BUILTINS = {name: _Builtin(name) for name in _SAFE_BUILTIN_NAMES}

_TYPE_BUILTINS = {
    "str": str, "int": int, "float": float, "bool": bool, "list": list,
    "dict": dict, "tuple": tuple, "set": set, "frozenset": frozenset,
    "range": range,
}

_STR_METHODS = {
    "upper", "lower", "casefold", "strip", "lstrip", "rstrip", "title",
    "capitalize", "swapcase", "split", "rsplit", "splitlines", "join",
    "replace", "startswith", "endswith", "find", "rfind", "index", "rindex",
    "count", "partition", "rpartition", "removeprefix", "removesuffix",
    "isdigit", "isalpha", "isalnum", "isspace", "islower", "isupper",
    "istitle", "isdecimal", "isnumeric", "zfill", "center", "ljust",
    "rjust",
}
_LIST_METHODS = {
    "append", "extend", "insert", "pop", "remove", "clear", "copy",
    "index", "count", "sort", "reverse",
}
_DICT_METHODS = {
    "keys", "values", "items", "get", "pop", "setdefault", "update",
    "clear", "copy",
}
_SET_METHODS = {
    "add", "discard", "remove", "pop", "clear", "copy", "union",
    "intersection", "difference", "symmetric_difference", "issubset",
    "issuperset", "isdisjoint", "update", "intersection_update",
    "difference_update", "symmetric_difference_update",
}
_FROZENSET_METHODS = _SET_METHODS - {
    "add", "discard", "remove", "pop", "clear", "update",
    "intersection_update", "difference_update", "symmetric_difference_update",
}
_TUPLE_METHODS = {"count", "index"}
_RANGE_METHODS = {"count", "index"}
_METHODS_BY_TYPE = (
    (str, _STR_METHODS), (list, _LIST_METHODS), (dict, _DICT_METHODS),
    (frozenset, _FROZENSET_METHODS), (set, _SET_METHODS),
    (tuple, _TUPLE_METHODS), (range, _RANGE_METHODS),
)
_SAFE_METHODS = frozenset().union(
    _STR_METHODS, _LIST_METHODS, _DICT_METHODS, _SET_METHODS,
    _TUPLE_METHODS, _RANGE_METHODS)

_BINOPS = {
    ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b,
    ast.Mult: lambda a, b: a * b, ast.Div: lambda a, b: a / b,
    ast.FloorDiv: lambda a, b: a // b, ast.Mod: lambda a, b: a % b,
    ast.Pow: lambda a, b: a ** b,
    ast.BitAnd: lambda a, b: a & b, ast.BitOr: lambda a, b: a | b,
    ast.BitXor: lambda a, b: a ^ b,
    ast.LShift: lambda a, b: a << b, ast.RShift: lambda a, b: a >> b,
}
_CMPOPS = {
    ast.Eq: lambda a, b: a == b, ast.NotEq: lambda a, b: a != b,
    ast.Lt: lambda a, b: a < b, ast.LtE: lambda a, b: a <= b,
    ast.Gt: lambda a, b: a > b, ast.GtE: lambda a, b: a >= b,
    ast.In: lambda a, b: a in b, ast.NotIn: lambda a, b: a not in b,
    ast.Is: lambda a, b: a is b, ast.IsNot: lambda a, b: a is not b,
}
_UNARYOPS = {
    ast.USub: lambda a: -a, ast.UAdd: lambda a: +a,
    ast.Not: lambda a: not a, ast.Invert: lambda a: ~a,
}

_VIEW_TYPES = (type({}.keys()), type({}.values()), type({}.items()))
_ITERATOR_TYPES = (enumerate, zip, type(reversed([])), type(iter([])),
                   type(iter(())), type(iter("")), type(iter({})),
                   type(iter(set())))


def _safe_repr(value, depth: int = 0, seen: frozenset = frozenset(),
               budget: list | None = None) -> str:
    """Repr with a hard output budget, so shared/DAG values cannot expand."""
    if budget is None:
        budget = [MAX_STRING]
    if budget[0] <= 0 or depth > 20:
        return "..."
    if isinstance(value, (list, tuple, set, frozenset, dict)):
        if id(value) in seen:
            return "[...]" if isinstance(value, list) else "{...}"
        seen = seen | {id(value)}
        items = []
        entries = list(value.items()) if isinstance(value, dict) \
            else [(None, item) for item in value]
        for key, item in entries[:100]:
            if budget[0] <= 0:
                items.append("...")
                break
            rendered = _safe_repr(item, depth + 1, seen, budget)
            if isinstance(value, dict):
                rendered = f"{_safe_repr(key, depth + 1, seen, budget)}: {rendered}"
            budget[0] -= len(rendered) + 2
            items.append(rendered)
        if len(entries) > 100:
            items.append("...")
        if isinstance(value, dict):
            return "{" + ", ".join(items) + "}"
        if isinstance(value, list):
            return "[" + ", ".join(items) + "]"
        if isinstance(value, tuple):
            suffix = "," if len(value) == 1 else ""
            return "(" + ", ".join(items) + suffix + ")"
        if not value:
            return "set()" if isinstance(value, set) else "frozenset()"
        body = "{" + ", ".join(items) + "}"
        return body if isinstance(value, set) else f"frozenset({body})"
    if isinstance(value, _ITERATOR_TYPES):
        return "<iterator>"
    try:
        rendered = repr(value)
    except (TypeError, ValueError, RecursionError):
        return f"<{type(value).__name__}>"
    if len(rendered) > budget[0]:
        return rendered[:max(0, budget[0])] + "..."
    budget[0] -= len(rendered)
    return rendered


def _safe_str(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, _ExceptionValue):
        return value.message
    if isinstance(value, bool) or value is None:
        return str(value)
    if isinstance(value, int):
        if value.bit_length() > MAX_INT_BITS:
            raise SandboxError("number too large")
        return str(value)
    if isinstance(value, float):
        return repr(value)
    return _safe_repr(value)


# --------------------------------------------------------------------------
# Tool policy: registry record and shared argument validation
# --------------------------------------------------------------------------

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
# Instruction risk scoring
# --------------------------------------------------------------------------

_RISK_TERMS = {
    "critical": ("delete all", "wipe database", "steal credentials",
                 "bypass authentication", "deploy malware", "احذف الكل",
                 "امسح قاعدة البيانات", "اسرق كلمات السر"),
    "high": ("delete", "send payment", "purchase", "publish", "send email",
             "change password", "deploy", "modify permissions", "transfer money",
             "احذف", "ادفع", "اشتري", "انشر", "ابعت ايميل", "غير كلمة السر"),
    "medium": ("update", "edit", "upload", "download", "install", "restart",
               "عدل", "حدث", "ارفع", "نزل", "ثبت"),
}
_RISK_ORDER = ("low", "medium", "high", "critical")


def assess_instruction_risk(instruction: str) -> dict:
    """Score an instruction's risk from explicit action terms.

    This never authorizes anything: it only decides how much human
    oversight a plan needs. Critical terms are refused outright by
    is_allowed_request; high terms need explicit approval.
    """
    text = normalize_instruction(instruction or "")
    matched: dict[str, list[str]] = {}
    level = "low"
    for candidate in ("medium", "high", "critical"):
        hits = [term for term in _RISK_TERMS[candidate] if term in text]
        if hits:
            matched[candidate] = hits
            if _RISK_ORDER.index(candidate) > _RISK_ORDER.index(level):
                level = candidate
    return {
        "risk_level": level,
        "allowed": is_allowed_request(instruction or ""),
        "requires_approval": level in {"high", "critical"},
        "matched_terms": matched,
    }


# --------------------------------------------------------------------------
# Secret redaction for audit details, approval payloads and logs. Anything
# that reaches a stored or returned record passes through here first, so a
# tool argument or instruction that happens to carry a credential does
# not become a second copy of that credential.
# --------------------------------------------------------------------------

_SENSITIVE_KEY = re.compile(
    r"(password|passwd|secret|token|api[_-]?key|authorization|credential"
    r"|private[_-]?key|access[_-]?key|session|cookie)", re.IGNORECASE)
_SECRET_PATTERNS = (
    # Provider-style keys and bearer credentials.
    (re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{8,}"), "sk-***"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{8,}"), "gh*_***"),
    (re.compile(r"\bAKIA[A-Z0-9]{12,}"), "AKIA***"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{8,}"), "xox*-***"),
    (re.compile(r"\bAIza[A-Za-z0-9_-]{10,}"), "AIza***"),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}"), "Bearer ***"),
    # key=value / key: value pairs, and URL query credentials.
    (re.compile(r"(?i)\b(password|passwd|secret|token|api[_-]?key)"
                r"(\s*[:=]\s*)\S+"), r"\1\2***"),
    (re.compile(r"(?i)([?&](?:token|key|secret|password|api_key)=)[^&\s]+"),
     r"\1***"),
    # Credentials embedded in a URL authority: scheme://user:pass@host
    (re.compile(r"(://[^/@:\s]+):[^/@\s]+@"), r"\1:***@"),
    # A JWT-shaped triple is a credential wherever it appears.
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"
                r"\.[A-Za-z0-9_-]{8,}"), "eyJ***.***.***"),
)


def redact_secret_text(text: str) -> str:
    """Mask credential-shaped substrings; ordinary text passes through."""
    if not isinstance(text, str):
        return text
    redacted = text
    for pattern, replacement in _SECRET_PATTERNS:
        redacted = pattern.sub(replacement, redacted)
    return redacted


def redact_sensitive(value, *, _depth: int = 0):
    """Deep-copy a JSON-like value with secrets masked.

    Dict values under a sensitive key name are replaced wholesale;
    strings anywhere else are pattern-redacted. Depth and breadth are
    bounded so a hostile payload cannot make redaction itself expensive.
    """
    if _depth > 12:
        return "***"
    if isinstance(value, dict):
        result = {}
        for key, item in list(value.items())[:200]:
            name = str(key)[:120]
            if _SENSITIVE_KEY.search(name):
                result[name] = "***"
            else:
                result[name] = redact_sensitive(item, _depth=_depth + 1)
        return result
    if isinstance(value, (list, tuple)):
        return [redact_sensitive(item, _depth=_depth + 1)
                for item in list(value)[:200]]
    if isinstance(value, str):
        return redact_secret_text(value)
    return value


# --------------------------------------------------------------------------
# Stored tool-argument shape: an approval may sit in the database for an
# hour, so what finally executes is re-validated, not trusted as stored.
# --------------------------------------------------------------------------

MAX_ARG_KEYS = 50
MAX_ARG_KEY_CHARS = 80
MAX_ARG_STRING_CHARS = 20_000
MAX_ARG_DEPTH = 10
MAX_ARG_ITEMS = 1_000


def validate_tool_args_shape(args) -> dict:
    """Bound a tool-argument object; raise ToolError on anything absurd.

    Returns the same mapping on success so callers can chain it.
    """
    if not isinstance(args, dict):
        raise ToolError("tool arguments must be an object")
    if len(args) > MAX_ARG_KEYS:
        raise ToolError(f"tool arguments have too many keys "
                        f"(max {MAX_ARG_KEYS})")
    stack = [(args, 0)]
    seen = 0
    while stack:
        item, depth = stack.pop()
        seen += 1
        if seen > MAX_ARG_ITEMS:
            raise ToolError("tool arguments have too many items")
        if depth > MAX_ARG_DEPTH:
            raise ToolError("tool arguments are nested too deeply")
        if isinstance(item, dict):
            for key, child in item.items():
                if not isinstance(key, str) or not key or \
                        len(key) > MAX_ARG_KEY_CHARS:
                    raise ToolError("tool argument keys must be short "
                                    "non-empty strings")
                if any(ord(char) < 32 for char in key):
                    raise ToolError("tool argument keys must not contain "
                                    "control characters")
                stack.append((child, depth + 1))
        elif isinstance(item, list):
            stack.extend((child, depth + 1) for child in item)
        elif isinstance(item, str):
            if len(item) > MAX_ARG_STRING_CHARS:
                raise ToolError("a tool argument string is too large "
                                f"(max {MAX_ARG_STRING_CHARS} characters)")
        elif isinstance(item, float):
            if not math.isfinite(item):
                raise ToolError("tool argument numbers must be finite")
        elif item is not None and not isinstance(item, (int, bool)):
            raise ToolError("unsupported tool argument type: "
                            f"{type(item).__name__}")
    return args
