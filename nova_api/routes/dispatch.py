"""Multi-agent dispatch endpoints with per-step status tracking.

Besides the original create/list/get/advance/fail, the UI drives
``POST /dispatch/{id}/retry``, ``POST /dispatch/{id}/cancel`` and
``POST /dispatch/{id}/steps/{index}/note``; completing/failing/approving a
specific step and the summary/next-ready views are exposed too.  State
conflicts are 409, unknown steps 404, bad input 400.  All endpoints are
scoped to the authenticated user.
"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from nova_api.db import get_db
from nova_api.models import AuditEvent, User
from nova_api.services import dispatch as dispatch_service
from nova_api.services.dependencies import current_user
from nova_api.services.dispatch import (
    DispatchError,
    DispatchNotFound,
    DispatchValidationError,
)

router = APIRouter()


class DispatchCreate(BaseModel):
    instruction: str = Field(min_length=1, max_length=4000)


class DispatchAdvance(BaseModel):
    result: str = Field(default="", max_length=2000)
    note: str = Field(default="", max_length=500)


class DispatchFail(BaseModel):
    reason: str = Field(default="", max_length=2000)
    index: int | None = None


class DispatchRetry(BaseModel):
    index: int | None = None
    force: bool = False


class DispatchCancel(BaseModel):
    reason: str = Field(default="", max_length=2000)


class StepNote(BaseModel):
    # The web UI sends both fields; accept either.
    note: str = Field(default="", max_length=500)
    text: str = Field(default="", max_length=500)


class StepComplete(BaseModel):
    result: str = Field(default="", max_length=2000)
    note: str = Field(default="", max_length=500)


def _own(db: Session, user: User, assignment_id: str):
    assignment = dispatch_service.get_dispatch(db, user.id, assignment_id)
    if assignment is None:
        raise HTTPException(status_code=404, detail="Assignment not found.")
    return assignment


def _audit(db: Session, user: User, event: str, assignment,
           **extra) -> None:
    db.add(AuditEvent(
        user_id=user.id, event_type=event,
        details={"assignment_id": assignment.id,
                 "status": assignment.status, **extra},
    ))
    db.commit()


def _run(db: Session, user: User, event: str, assignment, action,
         **extra):
    """Run a lifecycle action, mapping service errors to HTTP codes."""
    try:
        assignment = action()
    except DispatchNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except DispatchValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except DispatchError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    _audit(db, user, event, assignment, **extra)
    return dispatch_service.public(assignment)


@router.post("/dispatch", status_code=201)
def create(payload: DispatchCreate, user: User = Depends(current_user),
           db: Session = Depends(get_db)):
    try:
        assignment = dispatch_service.create_dispatch(
            db, user.id, payload.instruction)
    except DispatchError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _audit(db, user, "dispatch.created", assignment,
           agents=[step["agent"] for step in assignment.steps])
    return dispatch_service.public(assignment)


@router.get("/dispatch")
def list_all(user: User = Depends(current_user),
             db: Session = Depends(get_db)):
    rows = dispatch_service.list_dispatches(db, user.id)
    return {"assignments": [dispatch_service.public(row) for row in rows]}


@router.get("/dispatch/{assignment_id}")
def get_one(assignment_id: str, user: User = Depends(current_user),
            db: Session = Depends(get_db)):
    return dispatch_service.public(_own(db, user, assignment_id))


@router.get("/dispatch/{assignment_id}/summary")
def summary(assignment_id: str, user: User = Depends(current_user),
            db: Session = Depends(get_db)):
    return dispatch_service.dispatch_summary(_own(db, user, assignment_id))


@router.get("/dispatch/{assignment_id}/next-ready")
def next_ready(assignment_id: str, user: User = Depends(current_user),
               db: Session = Depends(get_db)):
    return dispatch_service.next_ready(_own(db, user, assignment_id))


@router.post("/dispatch/{assignment_id}/advance")
def advance(assignment_id: str, payload: DispatchAdvance,
            user: User = Depends(current_user),
            db: Session = Depends(get_db)):
    assignment = _own(db, user, assignment_id)
    return _run(db, user, "dispatch.advanced", assignment,
                lambda: dispatch_service.advance(
                    db, assignment, payload.result))


@router.post("/dispatch/{assignment_id}/fail")
def fail(assignment_id: str, payload: DispatchFail,
         user: User = Depends(current_user), db: Session = Depends(get_db)):
    assignment = _own(db, user, assignment_id)
    return _run(db, user, "dispatch.failed", assignment,
                lambda: dispatch_service.fail(
                    db, assignment, payload.reason, index=payload.index))


@router.post("/dispatch/{assignment_id}/retry")
def retry(assignment_id: str, payload: DispatchRetry = DispatchRetry(),
          user: User = Depends(current_user), db: Session = Depends(get_db)):
    assignment = _own(db, user, assignment_id)
    return _run(db, user, "dispatch.retried", assignment,
                lambda: dispatch_service.retry(
                    db, assignment, index=payload.index,
                    force=payload.force),
                index=payload.index)


@router.post("/dispatch/{assignment_id}/cancel")
def cancel(assignment_id: str, payload: DispatchCancel = DispatchCancel(),
           user: User = Depends(current_user),
           db: Session = Depends(get_db)):
    assignment = _own(db, user, assignment_id)
    return _run(db, user, "dispatch.cancelled", assignment,
                lambda: dispatch_service.cancel(
                    db, assignment, payload.reason))


@router.post("/dispatch/{assignment_id}/steps/{index}/complete")
def complete_step(assignment_id: str, index: int, payload: StepComplete,
                  user: User = Depends(current_user),
                  db: Session = Depends(get_db)):
    assignment = _own(db, user, assignment_id)
    return _run(db, user, "dispatch.step_completed", assignment,
                lambda: dispatch_service.complete_step(
                    db, assignment, index, result=payload.result,
                    note=payload.note),
                index=index)


@router.post("/dispatch/{assignment_id}/steps/{index}/fail")
def fail_step(assignment_id: str, index: int, payload: DispatchFail,
              user: User = Depends(current_user),
              db: Session = Depends(get_db)):
    assignment = _own(db, user, assignment_id)
    return _run(db, user, "dispatch.step_failed", assignment,
                lambda: dispatch_service.fail(
                    db, assignment, payload.reason, index=index),
                index=index)


@router.post("/dispatch/{assignment_id}/steps/{index}/note")
def step_note(assignment_id: str, index: int, payload: StepNote,
              user: User = Depends(current_user),
              db: Session = Depends(get_db)):
    assignment = _own(db, user, assignment_id)
    return _run(db, user, "dispatch.step_note", assignment,
                lambda: dispatch_service.add_note(
                    db, assignment, index, payload.note or payload.text),
                index=index)


@router.post("/dispatch/{assignment_id}/steps/{index}/approve")
def approve_step(assignment_id: str, index: int,
                 user: User = Depends(current_user),
                 db: Session = Depends(get_db)):
    assignment = _own(db, user, assignment_id)
    return _run(db, user, "dispatch.step_approved", assignment,
                lambda: dispatch_service.approve_step(db, assignment, index),
                index=index)
