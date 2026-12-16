"""Trial endpoints: start, countdown status, use, lock, activate.

Audit events carry statuses/counters only -- never activation codes.
"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from nova_api.db import get_db
from nova_api.models import User
from nova_api.services import trial as svc
from nova_api.services.dependencies import current_user

router = APIRouter()


class StartPayload(BaseModel):
    duration_seconds: int | None = Field(default=None, ge=1, le=3600)


class UsePayload(BaseModel):
    action: str = Field(default="use", min_length=1, max_length=40)


class ActivatePayload(BaseModel):
    code: str = Field(min_length=4, max_length=64)


def _run(action, locked_status: int = 422):
    try:
        return action()
    except svc.TrialError as exc:
        message = str(exc)
        status = 403 if "locked" in message else locked_status
        raise HTTPException(status_code=status, detail=message) from exc


@router.get("/trial/status")
def trial_status(user: User = Depends(current_user),
                 db: Session = Depends(get_db)):
    return svc.status(db, user)


@router.post("/trial/start", status_code=201)
def trial_start(payload: StartPayload,
                user: User = Depends(current_user),
                db: Session = Depends(get_db)):
    return _run(lambda: svc.start(db, user, payload.duration_seconds))


@router.post("/trial/use")
def trial_use(payload: UsePayload, user: User = Depends(current_user),
              db: Session = Depends(get_db)):
    return _run(lambda: svc.use_action(db, user, payload.action))


@router.get("/trial/check")
def trial_check(user: User = Depends(current_user),
                db: Session = Depends(get_db)):
    return svc.check_access(db, user)


@router.post("/trial/activation-code", status_code=201)
def trial_issue_code(user: User = Depends(current_user),
                     db: Session = Depends(get_db)):
    return svc.issue_activation_code(db, user)


@router.post("/trial/activate")
def trial_activate(payload: ActivatePayload,
                   user: User = Depends(current_user),
                   db: Session = Depends(get_db)):
    return _run(lambda: svc.activate_with_code(db, user, payload.code))


@router.post("/trial/activate-verified")
def trial_activate_verified(user: User = Depends(current_user),
                            db: Session = Depends(get_db)):
    return _run(lambda: svc.activate_verified_account(db, user))


@router.get("/trial/history")
def trial_history(limit: int = 20, user: User = Depends(current_user),
                  db: Session = Depends(get_db)):
    return svc.history(db, user, limit)
