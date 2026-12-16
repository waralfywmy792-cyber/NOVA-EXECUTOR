"""Tool Registry: every executable tool declares its permission and risk.

Only tools registered here can run. Each tool states the permission it needs,
its risk level, and whether a human approval is required before execution.
Safe local tools run immediately; anything touching the outside world must be
registered as high risk with approval required, and is refused until an
approval flow supplies that approval.
"""
from __future__ import annotations

import ast
import hashlib
import json
import operator
import re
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


TOOLS: dict[str, Tool] = {
    tool.name: tool
    for tool in [
        Tool("calc", "Safe arithmetic calculator", "tools.calc", "low", False, _calc),
        Tool("text_stats", "Count characters, words and lines", "tools.text", "low", False, _text_stats),
        Tool("json_validate", "Validate a JSON document", "tools.json", "low", False, _json_validate),
        Tool("sha256", "SHA-256 fingerprint of text", "tools.hash", "low", False, _sha256),
        Tool("utc_now", "Current UTC time", "tools.time", "low", False, _utc_now),
        Tool("echo", "Echo text back", "tools.echo", "low", False, _echo),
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
