"""Authenticated runtime and workspace metrics for the signed-in user.

The response keeps its original runtime/database/workspace blocks and adds
derived, decision-useful views: request error rate, database latency,
task completion ratio, and non-secret summaries of the tool registry,
sandbox limits and outbound integration policy. Nothing here exposes
another user's data, a secret value, or an allowlisted host name.
"""
import time
from collections import Counter
from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from nova_api.db import get_db
from nova_api.models import User
from nova_api.services import metrics as svc
from nova_api.services.dependencies import current_user
from nova_api.services.integrations import integration_policy
from nova_api.services.policy import MAX_CODE_CHARS, MAX_OUTPUT_CHARS, MAX_SECONDS, MAX_STEPS
from nova_api.services.tools import list_tools

router = APIRouter()


def _tool_summary() -> dict:
    tools = list_tools()
    return {
        "total": len(tools),
        "by_risk": dict(sorted(Counter(t["risk"] for t in tools).items())),
        "by_category": dict(sorted(Counter(t["category"] for t in tools).items())),
        "approval_required": sum(1 for t in tools if t["requires_approval"]),
    }


def _derived(runtime: dict, workspace: dict) -> dict:
    total_requests = runtime.get("total_requests", 0)
    total_errors = sum(runtime.get("errors_by_status", {}).values())
    by_status = workspace.get("tasks_by_status", {})
    finished = sum(by_status.get(status, 0)
                   for status in ("completed", "failed", "cancelled"))
    completed = by_status.get("completed", 0)
    return {
        "total_errors": total_errors,
        "error_rate_percent": (round(total_errors * 100 / total_requests, 2)
                               if total_requests else 0.0),
        "tasks_finished": finished,
        "task_completion_percent": (round(completed * 100 / finished, 2)
                                    if finished else 0.0),
        "attention": {
            "pending_approvals": workspace.get("pending_approvals", 0),
            "unread_notifications": workspace.get("unread_notifications", 0),
        },
    }


@router.get("/metrics")
def metrics(user: User = Depends(current_user), db: Session = Depends(get_db)):
    started = time.perf_counter()
    try:
        db.execute(text("SELECT 1"))
        database = "connected"
    except SQLAlchemyError:
        database = "unavailable"
    latency_ms = round((time.perf_counter() - started) * 1000, 2)
    runtime = svc.runtime_snapshot()
    workspace = svc.user_totals(db, user)
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "runtime": runtime,
        "database": database,
        "database_latency_ms": latency_ms,
        "workspace": workspace,
        "derived": _derived(runtime, workspace),
        "tools": _tool_summary(),
        "sandbox": {
            "max_code_chars": MAX_CODE_CHARS,
            "max_output_chars": MAX_OUTPUT_CHARS,
            "max_steps": MAX_STEPS,
            "max_seconds": MAX_SECONDS,
            "imports_allowed": False,
            "network_allowed": False,
        },
        "integrations": integration_policy(),
    }
