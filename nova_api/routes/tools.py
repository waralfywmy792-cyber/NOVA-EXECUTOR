"""Authenticated Tool Registry endpoints with a full audit trail."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from nova_api.db import get_db
from nova_api.models import Approval, AuditEvent, User
from nova_api.services.approval import new_approval_expiry
from nova_api.services.dependencies import current_user
from nova_api.services.tools import ToolApprovalRequired, ToolError, list_tools, run_tool

router = APIRouter()


class ToolRunRequest(BaseModel):
    args: dict = Field(default_factory=dict)


@router.get("/tools")
def tools(user: User = Depends(current_user)):
    return {"tools": list_tools()}


@router.post("/tools/{name}/run")
def run(
    name: str,
    payload: ToolRunRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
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
        db.add(AuditEvent(
            user_id=user.id, event_type="tool.approval_required",
            details={"tool": name, "approval_id": approval.id},
        ))
        db.commit()
        raise HTTPException(status_code=403, detail={
            "message": str(exc),
            "approval_id": approval.id,
            "expires_at": approval.expires_at.isoformat(),
        }) from exc
    except ToolError as exc:
        db.add(AuditEvent(
            user_id=user.id, event_type="tool.failed",
            details={"tool": name, "error": str(exc)},
        ))
        db.commit()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    db.add(AuditEvent(
        user_id=user.id, event_type="tool.executed",
        details={"tool": name, "permission": result["permission"]},
    ))
    db.commit()
    return result
