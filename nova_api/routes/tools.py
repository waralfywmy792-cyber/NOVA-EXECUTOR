"""Authenticated Tool Registry endpoints with a full audit trail.

GET /v1/tools lists the registry and accepts q/category/risk/
requires_approval filters plus a summary block, so the UI can search and
group without downloading semantics it must recompute. GET
/v1/tools/summary returns counts only. GET /v1/tools/{name} returns one
tool's public contract. POST /v1/tools/{name}/run executes safe tools
immediately and turns high-risk tools into a pending human approval;
every outcome is audited with argument *keys* only, never values, so a
secret passed as an argument cannot land in the audit log.
"""
import re
import time
from collections import Counter

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from nova_api.db import get_db
from nova_api.models import Approval, AuditEvent, User
from nova_api.services.approval import new_approval_expiry
from nova_api.services.dependencies import current_user
from nova_api.services.tools import ToolApprovalRequired, ToolError, list_tools, run_tool

router = APIRouter()

_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_RISKS = {"low", "medium", "high"}


class ToolRunRequest(BaseModel):
    args: dict = Field(default_factory=dict)


def _summary(tools: list[dict]) -> dict:
    return {
        "total": len(tools),
        "by_category": dict(sorted(Counter(
            tool["category"] for tool in tools).items())),
        "by_risk": {risk: sum(1 for tool in tools if tool["risk"] == risk)
                    for risk in ("low", "medium", "high")},
        "approval_required": sum(
            1 for tool in tools if tool["requires_approval"]),
        "runs_immediately": sum(
            1 for tool in tools if not tool["requires_approval"]),
    }


def _audit(db: Session, user: User, event_type: str, details: dict) -> None:
    db.add(AuditEvent(user_id=user.id, event_type=event_type, details=details))
    db.commit()


@router.get("/tools")
def tools(
    q: str = Query(default="", max_length=120),
    category: str = Query(default="", max_length=60),
    risk: str = Query(default="", max_length=10),
    requires_approval: bool | None = Query(default=None),
    user: User = Depends(current_user),
):
    if risk and risk not in _RISKS:
        raise HTTPException(
            status_code=400,
            detail="risk must be one of: low, medium, high")
    all_tools = list_tools()
    needle = q.strip().lower()
    selected = [
        tool for tool in all_tools
        if (not needle or needle in " ".join((
            tool["name"], tool["description"], tool["category"],
            tool["permission"], tool["risk"])).lower())
        and (not category or tool["category"] == category)
        and (not risk or tool["risk"] == risk)
        and (requires_approval is None
             or tool["requires_approval"] is requires_approval)
    ]
    return {
        "tools": selected,
        "count": len(selected),
        "summary": _summary(all_tools),
        "filters": {"q": q, "category": category, "risk": risk,
                    "requires_approval": requires_approval},
    }


@router.get("/tools/summary")
def tools_summary(user: User = Depends(current_user)):
    return {"summary": _summary(list_tools())}


@router.get("/tools/{name}")
def tool_detail(name: str, user: User = Depends(current_user)):
    for tool in list_tools():
        if tool["name"] == name:
            return {"tool": tool}
    raise HTTPException(status_code=404, detail=f"unknown tool: {name}")


@router.post("/tools/{name}/run")
def run(
    name: str,
    payload: ToolRunRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    if not _NAME_RE.match(name):
        _audit(db, user, "tool.failed",
               {"tool": name[:80], "error": "invalid tool name"})
        raise HTTPException(status_code=400, detail="invalid tool name")
    started = time.perf_counter()
    try:
        result = run_tool(name, payload.args, approved=False)
    except ToolApprovalRequired as exc:
        approval = Approval(
            user_id=user.id, kind="tool", tool_name=name,
            tool_args=payload.args,
            reason=f"High-risk tool {name} requires explicit human approval.",
            expires_at=new_approval_expiry(),
        )
        db.add(approval)
        db.flush()
        _audit(db, user, "tool.approval_required", {
            "tool": name, "approval_id": approval.id,
            "args_keys": sorted(payload.args)[:30],
        })
        raise HTTPException(status_code=403, detail={
            "message": str(exc),
            "approval_id": approval.id,
            "expires_at": approval.expires_at.isoformat(),
            "execute_via": f"/v1/approvals/{approval.id}/execute",
        }) from exc
    except ToolError as exc:
        _audit(db, user, "tool.failed", {
            "tool": name, "error": str(exc),
            "args_keys": sorted(payload.args)[:30],
            "duration_ms": round((time.perf_counter() - started) * 1000, 2),
        })
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    duration_ms = round((time.perf_counter() - started) * 1000, 2)
    _audit(db, user, "tool.executed", {
        "tool": name, "permission": result["permission"],
        "args_keys": sorted(payload.args)[:30],
        "duration_ms": duration_ms,
    })
    return {**result, "duration_ms": duration_ms}
