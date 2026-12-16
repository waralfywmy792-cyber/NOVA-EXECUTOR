"""Authenticated sandbox endpoint with a full audit trail."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from nova_api.db import get_db
from nova_api.models import AuditEvent, User
from nova_api.services.dependencies import current_user
from nova_api.services.sandbox import SandboxError, run_sandbox

router = APIRouter()


class SandboxRequest(BaseModel):
    code: str = Field(min_length=1, max_length=4000)


@router.post("/sandbox/run")
def run(
    payload: SandboxRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    try:
        result = run_sandbox(payload.code)
    except SandboxError as exc:
        db.add(AuditEvent(
            user_id=user.id, event_type="sandbox.rejected",
            details={"error": str(exc), "code_chars": len(payload.code)},
        ))
        db.commit()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    db.add(AuditEvent(
        user_id=user.id, event_type="sandbox.executed",
        details={"code_chars": len(payload.code), "steps": result["steps"]},
    ))
    db.commit()
    return result
