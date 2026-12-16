"""Authenticated sandbox endpoints with a full audit trail.

POST /v1/sandbox/run executes one snippet in the restricted interpreter
(no imports, files, network or workspace access). POST /v1/sandbox/batch
runs up to 10 snippets, each in a fresh isolated interpreter. GET
/v1/sandbox/limits and /capabilities publish the enforced bounds and the
exact builtin/method whitelist, generated from the same tables the
interpreter enforces, so the UI never hard-codes numbers that drift.
POST /v1/sandbox/check is a syntax-only pre-flight and POST
/v1/sandbox/analyze a fuller static report (functions, loops, calls,
warnings); neither executes a statement. GET /v1/sandbox/examples lists
curated snippets the user can run with one call. Audit events record
sizes, counts and outcomes only, never the submitted code.
"""
import ast
import time

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from nova_api.db import get_db
from nova_api.models import AuditEvent, User
from nova_api.services.dependencies import current_user
from nova_api.services.policy import MAX_AST_NODES
from nova_api.services.sandbox import (
    SandboxError,
    analyze_sandbox_code,
    run_sandbox,
    run_sandbox_batch,
    sandbox_capabilities,
)
from nova_api.services.sandbox import sandbox_limits as service_sandbox_limits

router = APIRouter()


class SandboxRequest(BaseModel):
    code: str = Field(min_length=1, max_length=4000)


class SandboxBatchRequest(BaseModel):
    codes: list[str] = Field(min_length=1, max_length=10)
    stop_on_error: bool = False


def _limits() -> dict:
    # One source of truth: the service publishes what the interpreter
    # enforces; the route only adds the workspace-access fact.
    return {**service_sandbox_limits(), "workspace_access": False}


def _audit(db: Session, user: User, event_type: str, details: dict) -> None:
    db.add(AuditEvent(user_id=user.id, event_type=event_type, details=details))
    db.commit()


_EXAMPLES = [
    {"id": "sum_squares", "category": "math",
     "title_ar": "مجموع المربعات", "title_en": "Sum of squares",
     "code": "total = sum(i * i for i in range(1, 11))\nprint(total)\ntotal"},
    {"id": "fibonacci", "category": "functions",
     "title_ar": "فيبوناتشي بالتكرار", "title_en": "Recursive Fibonacci",
     "code": "def fib(n):\n    return n if n < 2 else fib(n - 1) + fib(n - 2)\n"
             "[fib(i) for i in range(10)]"},
    {"id": "primes", "category": "math",
     "title_ar": "الأعداد الأولية", "title_en": "Primes under 50",
     "code": "def is_prime(n):\n    return n > 1 and all(n % d for d in range(2, n))\n"
             "[n for n in range(50) if is_prime(n)]"},
    {"id": "word_frequency", "category": "text",
     "title_ar": "تكرار الكلمات", "title_en": "Word frequency",
     "code": "text = 'nova executor nova sandbox nova'\ncounts = {}\n"
             "for word in text.split():\n    counts[word] = counts.get(word, 0) + 1\n"
             "sorted(counts.items(), key=lambda pair: -pair[1])"},
    {"id": "arabic_text", "category": "text",
     "title_ar": "نص عربي", "title_en": "Arabic text handling",
     "code": "words = ['سلام', 'نور', 'قمر', 'سلام']\n"
             "print(' '.join(sorted(set(words))))\nlen(words)"},
    {"id": "grades_report", "category": "data",
     "title_ar": "تقرير درجات", "title_en": "Grades report with f-strings",
     "code": "grades = {'أحمد': 90, 'سارة': 75, 'عمر': 60}\n"
             "for name, score in grades.items():\n"
             "    print(f'{name}: {score} ({score / 100:.0%})')\n"
             "sum(grades.values()) / len(grades)"},
    {"id": "safe_division", "category": "errors",
     "title_ar": "قسمة آمنة", "title_en": "Catching runtime errors",
     "code": "results = []\nfor value in [10, 0, 5]:\n    try:\n"
             "        results.append(100 // value)\n"
             "    except ZeroDivisionError:\n        results.append('لا يمكن القسمة على صفر')\n"
             "results"},
    {"id": "matrix", "category": "data",
     "title_ar": "مصفوفة وجدول ضرب", "title_en": "Multiplication table",
     "code": "table = [[row * col for col in range(1, 6)] for row in range(1, 6)]\n"
             "for row in table:\n    print(row)\ntable[2][3]"},
]


@router.get("/sandbox/limits")
def sandbox_limits(user: User = Depends(current_user)):
    return {"limits": _limits()}


@router.get("/sandbox/capabilities")
def sandbox_capabilities_route(user: User = Depends(current_user)):
    capabilities = sandbox_capabilities()
    return {"capabilities": capabilities,
            "counts": {"builtins": len(capabilities["builtins"]),
                       "methods": len(capabilities["methods"]),
                       "exceptions": len(capabilities["exceptions"]),
                       "constructs": len(capabilities["constructs"])}}


@router.get("/sandbox/examples")
def sandbox_examples(user: User = Depends(current_user)):
    return {"examples": _EXAMPLES, "count": len(_EXAMPLES),
            "categories": sorted({example["category"]
                                  for example in _EXAMPLES})}


@router.post("/sandbox/examples/{example_id}/run")
def sandbox_example_run(
    example_id: str,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    example = next((item for item in _EXAMPLES if item["id"] == example_id),
                   None)
    if example is None:
        raise HTTPException(status_code=404,
                            detail=f"unknown example: {example_id}")
    started = time.perf_counter()
    try:
        result = run_sandbox(example["code"])
    except SandboxError as exc:  # a broken example is our bug; surface it
        _audit(db, user, "sandbox.example_failed",
               {"example": example_id, "error": str(exc)})
        raise HTTPException(
            status_code=500,
            detail=f"example {example_id} failed: {exc}") from exc
    duration_ms = round((time.perf_counter() - started) * 1000, 2)
    _audit(db, user, "sandbox.example_executed",
           {"example": example_id, "steps": result["steps"],
            "duration_ms": duration_ms})
    return {"example": example, **result, "duration_ms": duration_ms}


@router.post("/sandbox/analyze")
def analyze(
    payload: SandboxRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Full static report; the snippet is parsed and checked, never run."""
    try:
        report = analyze_sandbox_code(payload.code)
    except SandboxError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _audit(db, user, "sandbox.analyzed", {
        "valid": report["valid"], "code_chars": len(payload.code),
        "ast_nodes": report.get("ast_nodes"),
        "warnings": len(report.get("warnings", [])),
    })
    return {"analysis": report}


@router.post("/sandbox/batch")
def batch(
    payload: SandboxBatchRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Run snippets in isolation; one failure never poisons the others."""
    started = time.perf_counter()
    try:
        outcome = run_sandbox_batch(payload.codes,
                                    stop_on_error=payload.stop_on_error)
    except SandboxError as exc:
        _audit(db, user, "sandbox.batch_rejected",
               {"error": str(exc), "requested": len(payload.codes)})
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    duration_ms = round((time.perf_counter() - started) * 1000, 2)
    _audit(db, user, "sandbox.batch_executed",
           {**outcome["summary"], "duration_ms": duration_ms})
    return {**outcome, "duration_ms": duration_ms}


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
    analysis = analyze_sandbox_code(code)
    _audit(db, user, "sandbox.checked", {
        "valid_syntax": True, "code_chars": len(code),
        "ast_nodes": nodes, "blocked_imports": blocked[:20],
        "whitelist_valid": analysis["valid"],
        "warnings": len(analysis["warnings"]),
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
        "whitelist_valid": analysis["valid"],
        "whitelist_error": analysis["error"],
        "warnings": analysis["warnings"],
        "loops": analysis["loops"],
        "defined_names": analysis["defined_names"],
        "complexity": analysis["complexity"],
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


# ---------------------------------------------------------------------------
# Own run history, example search and batch pre-flight.  History is built
# from the audit trail, which stores sizes and outcomes only, so a user's
# submitted code is never replayed back from storage.
# ---------------------------------------------------------------------------


class SandboxCheckBatchRequest(BaseModel):
    codes: list[str] = Field(min_length=1, max_length=10)


def _own_sandbox_events(db: Session, user: User, limit: int,
                        offset: int = 0) -> list[AuditEvent]:
    return db.scalars(
        select(AuditEvent)
        .where(AuditEvent.user_id == user.id,
               AuditEvent.event_type.like("sandbox.%"))
        .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
        .limit(limit).offset(offset)).all()


@router.get("/sandbox/history")
def sandbox_history(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """The caller's sandbox outcomes: sizes, steps and timing, no code."""
    rows = _own_sandbox_events(db, user, limit, offset)
    events = []
    for row in rows:
        details = row.details or {}
        events.append({
            "id": row.id,
            "event_type": row.event_type,
            "code_chars": details.get("code_chars"),
            "steps": details.get("steps"),
            "output_chars": details.get("output_chars"),
            "duration_ms": details.get("duration_ms"),
            "example": details.get("example"),
            "error": (str(details["error"])[:200]
                      if details.get("error") else None),
            "created_at": row.created_at.isoformat(),
        })
    return {"events": events, "count": len(events)}


@router.get("/sandbox/history/summary")
def sandbox_history_summary(
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Success rate and timing over the caller's recent sandbox use."""
    rows = _own_sandbox_events(db, user, 500)
    by_type: dict[str, int] = {}
    durations: list[float] = []
    total_steps = 0
    for row in rows:
        by_type[row.event_type] = by_type.get(row.event_type, 0) + 1
        details = row.details or {}
        if isinstance(details.get("duration_ms"), (int, float)):
            durations.append(float(details["duration_ms"]))
        if isinstance(details.get("steps"), int):
            total_steps += details["steps"]
    executed = (by_type.get("sandbox.executed", 0)
                + by_type.get("sandbox.example_executed", 0)
                + by_type.get("sandbox.batch_executed", 0))
    rejected = (by_type.get("sandbox.rejected", 0)
                + by_type.get("sandbox.batch_rejected", 0)
                + by_type.get("sandbox.example_failed", 0))
    attempts = executed + rejected
    return {
        "total_events": len(rows),
        "by_event_type": by_type,
        "executed": executed,
        "rejected": rejected,
        "success_rate": round(executed / attempts, 4) if attempts else None,
        "total_steps": total_steps,
        "average_duration_ms": (
            round(sum(durations) / len(durations), 2) if durations else None),
        "slowest_duration_ms": max(durations) if durations else None,
        "last_event_at": rows[0].created_at.isoformat() if rows else None,
    }


@router.get("/sandbox/examples/search")
def sandbox_examples_search(
    q: str = Query(default="", max_length=80),
    category: str | None = Query(default=None, max_length=40),
    user: User = Depends(current_user),
):
    """Filter curated examples by text (EN/AR/id) and category."""
    needle = q.strip().casefold()
    matches = []
    for example in _EXAMPLES:
        if category and example["category"] != category:
            continue
        haystack = " ".join([
            example["id"], example["category"], example["title_en"],
            example["title_ar"], example["code"],
        ]).casefold()
        if needle and needle not in haystack:
            continue
        matches.append(example)
    return {
        "examples": matches,
        "count": len(matches),
        "categories": sorted({item["category"] for item in _EXAMPLES}),
        "query": q,
        "category": category,
    }


@router.post("/sandbox/check-batch")
def check_batch(
    payload: SandboxCheckBatchRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Static-check up to 10 snippets; none of them is executed."""
    results = []
    for index, code in enumerate(payload.codes):
        if not isinstance(code, str) or not code.strip():
            results.append({"index": index, "valid": False,
                            "error": "code is required",
                            "warnings": [], "complexity": None})
            continue
        if len(code) > 4000:
            results.append({"index": index, "valid": False,
                            "error": "code exceeds 4000 characters",
                            "warnings": [], "complexity": None})
            continue
        report = analyze_sandbox_code(code)
        results.append({
            "index": index,
            "valid": bool(report["valid"]),
            "error": report.get("error"),
            "warnings": report.get("warnings", []),
            "complexity": report.get("complexity"),
            "ast_nodes": report.get("ast_nodes"),
            "functions": report.get("functions", []),
            "loops": report.get("loops"),
        })
    valid_count = sum(1 for row in results if row["valid"])
    _audit(db, user, "sandbox.check_batch", {
        "requested": len(payload.codes), "valid": valid_count})
    return {
        "results": results,
        "requested": len(payload.codes),
        "valid": valid_count,
        "invalid": len(results) - valid_count,
        "executed": False,
    }
