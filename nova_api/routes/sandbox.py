"""Authenticated sandbox endpoints with a full audit trail.

POST /v1/sandbox/run executes one snippet in the restricted interpreter
(no imports, files, network or workspace access). GET /v1/sandbox/limits
publishes the enforced bounds so the UI can show them honestly instead of
hard-coding numbers that drift. POST /v1/sandbox/check is a syntax-only
pre-flight: it parses the code, counts AST nodes, and names any imports
that the sandbox would refuse, without executing a single statement.
"""
import ast
import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from nova_api.db import get_db
from nova_api.models import AuditEvent, User
from nova_api.services.dependencies import current_user
from nova_api.services.policy import (
    MAX_AST_DEPTH,
    MAX_AST_NODES,
    MAX_CALL_DEPTH,
    MAX_CODE_CHARS,
    MAX_OUTPUT_CHARS,
    MAX_SECONDS,
    MAX_STEPS,
)
from nova_api.services.sandbox import SandboxError, run_sandbox

router = APIRouter()


class SandboxRequest(BaseModel):
    code: str = Field(min_length=1, max_length=4000)


def _limits() -> dict:
    return {
        "max_code_chars": MAX_CODE_CHARS,
        "max_output_chars": MAX_OUTPUT_CHARS,
        "max_steps": MAX_STEPS,
        "max_seconds": MAX_SECONDS,
        "max_ast_nodes": MAX_AST_NODES,
        "max_ast_depth": MAX_AST_DEPTH,
        "max_call_depth": MAX_CALL_DEPTH,
        "imports_allowed": False,
        "files_allowed": False,
        "network_allowed": False,
        "workspace_access": False,
    }


def _audit(db: Session, user: User, event_type: str, details: dict) -> None:
    db.add(AuditEvent(user_id=user.id, event_type=event_type, details=details))
    db.commit()


@router.get("/sandbox/limits")
def sandbox_limits(user: User = Depends(current_user)):
    return {"limits": _limits()}


@router.post("/sandbox/check")
def check(
    payload: SandboxRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Parse-only pre-flight; nothing in the snippet is executed."""
    code = payload.code
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        _audit(db, user, "sandbox.checked",
               {"valid_syntax": False, "code_chars": len(code)})
        return {
            "valid_syntax": False,
            "error": f"line {exc.lineno or 1}: {exc.msg}",
            "line": exc.lineno,
            "executed": False,
            "limits": _limits(),
        }
    imports: list[str] = []
    functions: list[str] = []
    nodes = 0
    for node in ast.walk(tree):
        nodes += 1
        if isinstance(node, ast.Import):
            imports.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imports.append(node.module or "")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            functions.append(node.name)
    blocked = sorted({name for name in imports if name})
    _audit(db, user, "sandbox.checked", {
        "valid_syntax": True, "code_chars": len(code),
        "ast_nodes": nodes, "blocked_imports": blocked[:20],
    })
    return {
        "valid_syntax": True,
        "error": None,
        "executed": False,
        "code_chars": len(code),
        "code_lines": code.count("\n") + 1 if code else 0,
        "ast_nodes": nodes,
        "functions": functions[:50],
        "blocked_imports": blocked,
        "would_run": not blocked and nodes <= MAX_AST_NODES,
        "limits": _limits(),
    }


@router.post("/sandbox/run")
def run(
    payload: SandboxRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    started = time.perf_counter()
    try:
        result = run_sandbox(payload.code)
    except SandboxError as exc:
        _audit(db, user, "sandbox.rejected", {
            "error": str(exc), "code_chars": len(payload.code),
            "duration_ms": round((time.perf_counter() - started) * 1000, 2),
        })
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    duration_ms = round((time.perf_counter() - started) * 1000, 2)
    _audit(db, user, "sandbox.executed", {
        "code_chars": len(payload.code), "steps": result["steps"],
        "output_chars": len(result.get("output", "")),
        "duration_ms": duration_ms,
    })
    return {
        **result,
        "duration_ms": duration_ms,
        "code_chars": len(payload.code),
        "code_lines": payload.code.count("\n") + 1,
        "output_chars": len(result.get("output", "")),
    }
