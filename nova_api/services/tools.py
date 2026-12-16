"""Tool Registry: every executable tool declares its permission and risk.

Only tools registered here can run. Each tool states the permission it needs,
its risk level, and whether a human approval is required before execution.
Safe local tools run immediately; anything touching the outside world must be
registered as high risk with approval required, and is refused until an
approval flow supplies that approval.
"""
from __future__ import annotations

import ast
import base64
import csv
import hashlib
import io
import json
import operator
import re
import secrets
import string
import unicodedata
import uuid
from collections import Counter
from datetime import date, timedelta
from urllib.parse import quote, unquote
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable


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

    def public(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "permission": self.permission,
            "risk": self.risk,
            "requires_approval": self.requires_approval,
        }


_OPS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.Mod: operator.mod, ast.Pow: operator.pow,
    ast.USub: operator.neg, ast.UAdd: operator.pos,
}


def _calc(args: dict) -> dict:
    expr = str(args.get("expression", "")).strip()
    if not expr or len(expr) > 200:
        raise ToolError("expression is required (max 200 characters)")

    def ev(node):
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
            return _OPS[type(node.op)](ev(node.left), ev(node.right))
        if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
            return _OPS[type(node.op)](ev(node.operand))
        raise ToolError("only arithmetic is allowed")

    try:
        return {"result": ev(ast.parse(expr, mode="eval"))}
    except ToolError:
        raise
    except Exception as exc:
        raise ToolError("invalid arithmetic expression") from exc


def _text_stats(args: dict) -> dict:
    text = str(args.get("text", ""))
    words = re.findall(r"\S+", text)
    return {
        "characters": len(text),
        "words": len(words),
        "lines": text.count("\n") + 1 if text else 0,
    }


def _json_validate(args: dict) -> dict:
    raw = str(args.get("json", ""))
    try:
        value = json.loads(raw)
    except Exception as exc:
        raise ToolError("invalid JSON") from exc
    return {"valid": True, "type": type(value).__name__}


def _sha256(args: dict) -> dict:
    text = str(args.get("text", ""))
    return {"sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()}


def _utc_now(args: dict) -> dict:
    return {"utc": datetime.now(timezone.utc).isoformat()}


def _echo(args: dict) -> dict:
    return {"text": str(args.get("text", ""))[:2000]}



def _slugify(args: dict) -> dict:
    text = unicodedata.normalize("NFKD", str(args.get("text", "")))
    text = text.encode("ascii", "ignore").decode().lower()
    slug = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return {"slug": slug[:120]}


def _word_frequency(args: dict) -> dict:
    words = re.findall(r"[^\W_]+", str(args.get("text", "")).lower(), flags=re.UNICODE)
    top = Counter(words).most_common(20)
    return {"total_words": len(words), "top": [{"word": w, "count": c} for w, c in top]}


def _extract_links(args: dict) -> dict:
    text = str(args.get("text", ""))
    return {
        "urls": re.findall(r"https?://[^\s<>\"']+", text)[:50],
        "emails": re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", text)[:50],
    }


def _base64_encode(args: dict) -> dict:
    raw = str(args.get("text", "")).encode("utf-8")
    if len(raw) > 10000:
        raise ToolError("text too large")
    return {"base64": base64.b64encode(raw).decode("ascii")}


def _base64_decode(args: dict) -> dict:
    try:
        raw = base64.b64decode(str(args.get("base64", "")), validate=True)
        return {"text": raw.decode("utf-8")}
    except Exception as exc:
        raise ToolError("invalid base64") from exc


def _url_encode(args: dict) -> dict:
    return {"encoded": quote(str(args.get("text", "")), safe="")}


def _url_decode(args: dict) -> dict:
    return {"decoded": unquote(str(args.get("text", "")))}


def _temperature(args: dict) -> dict:
    try:
        value = float(args["value"])
    except Exception as exc:
        raise ToolError("value must be a number") from exc
    unit = str(args.get("from", "c")).lower()
    if unit == "c":
        return {"celsius": value, "fahrenheit": value * 9 / 5 + 32, "kelvin": value + 273.15}
    if unit == "f":
        celsius = (value - 32) * 5 / 9
        return {"celsius": celsius, "fahrenheit": value, "kelvin": celsius + 273.15}
    raise ToolError("from must be c or f")


_LENGTH = {"mm": 0.001, "cm": 0.01, "m": 1.0, "km": 1000.0,
           "in": 0.0254, "ft": 0.3048, "mi": 1609.344}


def _length_convert(args: dict) -> dict:
    try:
        value = float(args["value"])
        metres = value * _LENGTH[str(args["from"]).lower()]
        return {"result": metres / _LENGTH[str(args["to"]).lower()],
                "from": args["from"], "to": args["to"]}
    except ToolError:
        raise
    except Exception as exc:
        raise ToolError("use value, from and to with mm/cm/m/km/in/ft/mi") from exc


def _parse_date(value) -> date:
    try:
        return date.fromisoformat(str(value))
    except Exception as exc:
        raise ToolError("date must be YYYY-MM-DD") from exc


def _date_add(args: dict) -> dict:
    start = _parse_date(args.get("date"))
    try:
        days = int(args.get("days", 0))
    except Exception as exc:
        raise ToolError("days must be an integer") from exc
    if abs(days) > 36500:
        raise ToolError("days out of range")
    return {"date": (start + timedelta(days=days)).isoformat()}


def _days_between(args: dict) -> dict:
    start, end = _parse_date(args.get("start")), _parse_date(args.get("end"))
    return {"days": (end - start).days}


def _csv_to_json(args: dict) -> dict:
    raw = str(args.get("csv", ""))
    if len(raw) > 20000:
        raise ToolError("csv too large")
    rows = list(csv.DictReader(io.StringIO(raw)))
    if len(rows) > 500:
        raise ToolError("too many rows")
    return {"rows": rows, "count": len(rows)}


def _json_format(args: dict) -> dict:
    try:
        value = json.loads(str(args.get("json", "")))
    except Exception as exc:
        raise ToolError("invalid JSON") from exc
    return {"formatted": json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True)}


def _uuid_generate(args: dict) -> dict:
    return {"uuid": str(uuid.uuid4())}


def _password_strength(args: dict) -> dict:
    password = str(args.get("password", ""))
    checks = {
        "length_12_plus": len(password) >= 12,
        "lowercase": any(c.islower() for c in password),
        "uppercase": any(c.isupper() for c in password),
        "digit": any(c.isdigit() for c in password),
        "symbol": any(c in string.punctuation for c in password),
    }
    score = sum(checks.values())
    label = ["very weak", "weak", "fair", "good", "strong", "excellent"][score]
    return {"score": score, "label": label, "checks": checks}


def _random_token(args: dict) -> dict:
    try:
        length = int(args.get("length", 32))
    except Exception as exc:
        raise ToolError("length must be an integer") from exc
    if not 8 <= length <= 128:
        raise ToolError("length must be between 8 and 128")
    return {"token": secrets.token_urlsafe(length)}


def _number_stats(args: dict) -> dict:
    values = args.get("numbers")
    if not isinstance(values, list) or not values or len(values) > 1000:
        raise ToolError("numbers must be a non-empty list (max 1000)")
    try:
        nums = [float(v) for v in values]
    except Exception as exc:
        raise ToolError("numbers must be numeric") from exc
    ordered = sorted(nums)
    mid = len(ordered) // 2
    median = ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2
    return {"count": len(nums), "sum": sum(nums), "mean": sum(nums) / len(nums),
            "median": median, "min": min(nums), "max": max(nums)}


def _http_get(args: dict) -> dict:
    from nova_api.services.integrations import IntegrationError, SafeHttpClient
    url = str(args.get("url", "")).strip()
    if not url:
        raise ToolError("url is required")
    try:
        result = SafeHttpClient().get(url)
    except IntegrationError as exc:
        raise ToolError(str(exc)) from exc
    result["text"] = result["text"][:4000]
    return result


def _browser_fetch(args: dict) -> dict:
    from nova_api.services.browser import BrowserError, fetch_page
    url = str(args.get("url", "")).strip()
    if not url:
        raise ToolError("url is required")
    try:
        return fetch_page(url)
    except BrowserError as exc:
        raise ToolError(str(exc)) from exc


TOOLS: dict[str, Tool] = {
    tool.name: tool
    for tool in [
        Tool("calc", "Safe arithmetic calculator", "tools.calc", "low", False, _calc),
        Tool("text_stats", "Count characters, words and lines", "tools.text", "low", False, _text_stats),
        Tool("json_validate", "Validate a JSON document", "tools.json", "low", False, _json_validate),
        Tool("sha256", "SHA-256 fingerprint of text", "tools.hash", "low", False, _sha256),
        Tool("utc_now", "Current UTC time", "tools.time", "low", False, _utc_now),
        Tool("echo", "Echo text back", "tools.echo", "low", False, _echo),
        Tool("slugify", "Turn text into a URL slug", "tools.text", "low", False, _slugify),
        Tool("word_frequency", "Most frequent words in text", "tools.text", "low", False, _word_frequency),
        Tool("extract_links", "Extract URLs and emails from text", "tools.text", "low", False, _extract_links),
        Tool("base64_encode", "Encode text as base64", "tools.encoding", "low", False, _base64_encode),
        Tool("base64_decode", "Decode base64 text", "tools.encoding", "low", False, _base64_decode),
        Tool("url_encode", "Percent-encode text for a URL", "tools.encoding", "low", False, _url_encode),
        Tool("url_decode", "Decode percent-encoded text", "tools.encoding", "low", False, _url_decode),
        Tool("temperature_convert", "Convert Celsius/Fahrenheit/Kelvin", "tools.convert", "low", False, _temperature),
        Tool("length_convert", "Convert length units", "tools.convert", "low", False, _length_convert),
        Tool("date_add", "Add days to a date", "tools.date", "low", False, _date_add),
        Tool("days_between", "Days between two dates", "tools.date", "low", False, _days_between),
        Tool("csv_to_json", "Parse CSV text into rows", "tools.data", "low", False, _csv_to_json),
        Tool("json_format", "Pretty-print JSON", "tools.data", "low", False, _json_format),
        Tool("uuid_generate", "Generate a random UUID", "tools.id", "low", False, _uuid_generate),
        Tool("password_strength", "Score password strength locally", "tools.security", "low", False, _password_strength),
        Tool("random_token", "Generate a secure random token", "tools.security", "low", False, _random_token),
        Tool("number_stats", "Statistics for a list of numbers", "tools.data", "low", False, _number_stats),
        Tool("http_get", "Fetch an allowlisted HTTPS URL (approval required)", "tools.integration.http_get", "high", True, _http_get),
        Tool("browser_fetch", "Read an approved public page: title, text, links (approval required)", "tools.browser.fetch", "high", True, _browser_fetch),
    ]
}


def list_tools() -> list[dict]:
    return [tool.public() for tool in TOOLS.values()]


def run_tool(name: str, args: dict, approved: bool = False) -> dict:
    tool = TOOLS.get(name)
    if tool is None:
        raise ToolError(f"unknown tool: {name}")
    if tool.requires_approval and not approved:
        raise ToolApprovalRequired(f"tool {name} requires human approval")
    if not isinstance(args, dict):
        raise ToolError("args must be an object")
    return {"tool": tool.name, "permission": tool.permission, "output": tool.handler(args)}
