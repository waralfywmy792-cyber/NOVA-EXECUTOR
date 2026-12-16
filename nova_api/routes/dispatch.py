"""Multi-agent dispatch endpoints with per-step status tracking."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from nova_api.db import get_db
from nova_api.models import AuditEvent, User
from nova_api.services import dispatch as dispatch_service
from nova_api.services.dependencies import current_user
from nova_api.services.dispatch import DispatchError

router = APIRouter()


class DispatchCreate(BaseModel):
    instruction: str = Field(min_length=1, max_length=4000)


class DispatchAdvance(BaseModel):
    result: str = Field(default="", max_length=2000)


class DispatchFail(BaseModel):
    reason: str = Field(default="", max_length=2000)


def _own(db: Session, user: User, assignment_id: str):
    assignment = dispatch_service.get_dispatch(db, user.id, assignment_id)
    if assignment is None:
        raise HTTPException(status_code=404, detail="Assignment not found.")
    return assignment


@router.post("/dispatch", status_code=201)
def create(payload: DispatchCreate, user: User = Depends(current_user),
           db: Session = Depends(get_db)):
    try:
        assignment = dispatch_service.create_dispatch(db, user.id, payload.instruction)
    except DispatchError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    db.add(AuditEvent(
        user_id=user.id, event_type="dispatch.created",
        details={"assignment_id": assignment.id,
                 "agents": [s["agent"] for s in assignment.steps]},
    ))
    db.commit()
    return dispatch_service.public(assignment)


@router.get("/dispatch")
def list_all(user: User = Depends(current_user), db: Session = Depends(get_db)):
    rows = dispatch_service.list_dispatches(db, user.id)
    return {"assignments": [dispatch_service.public(row) for row in rows]}


@router.get("/dispatch/{assignment_id}")
def get_one(assignment_id: str, user: User = Depends(current_user),
            db: Session = Depends(get_db)):
    return dispatch_service.public(_own(db, user, assignment_id))


@router.post("/dispatch/{assignment_id}/advance")
def advance(assignment_id: str, payload: DispatchAdvance,
            user: User = Depends(current_user), db: Session = Depends(get_db)):
    assignment = _own(db, user, assignment_id)
    try:
        assignment = dispatch_service.advance(db, assignment, payload.result)
    except DispatchError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    db.add(AuditEvent(
        user_id=user.id, event_type="dispatch.advanced",
        details={"assignment_id": assignment.id, "status": assignment.status},
    ))
    db.commit()
    return dispatch_service.public(assignment)


@router.post("/dispatch/{assignment_id}/fail")
def fail(assignment_id: str, payload: DispatchFail,
         user: User = Depends(current_user), db: Session = Depends(get_db)):
    assignment = _own(db, user, assignment_id)
    try:
        assignment = dispatch_service.fail(db, assignment, payload.reason)
    except DispatchError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    db.add(AuditEvent(
        user_id=user.id, event_type="dispatch.failed",
        details={"assignment_id": assignment.id},
    ))
    db.commit()
    return dispatch_service.public(assignment)
