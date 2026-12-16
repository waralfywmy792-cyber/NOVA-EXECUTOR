"""VAX endpoints: system board, routing, composite runs, tracking.

Audit events carry step names, risk and durations only -- never the
command text, pipeline text, or decrypted values.
"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from vax_api.db import get_db
from vax_api.models import User
from vax_api.services import vax as svc
from vax_api.services.dependencies import current_user
from vax_api.services.vax_registry import route_command

router = APIRouter()


class RoutePayload(BaseModel):
    command: str = Field(min_length=1, max_length=2000)


class RunPayload(BaseModel):
    command: str = Field(default="", max_length=2000)
    text: str = Field(default="", max_length=svc.MAX_TEXT)
    steps: list[str] | None = None
    envelope: dict | None = None


class ExecutePayload(BaseModel):
    text: str = Field(default="", max_length=svc.MAX_TEXT)
    envelope: dict | None = None


def _run(action):
    try:
        return action()
    except svc.VaxError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/vax/systems")
def vax_systems(user: User = Depends(current_user),
                 db: Session = Depends(get_db)):
    return svc.systems_status(db, user)


@router.post("/vax/route")
def vax_route(payload: RoutePayload,
               user: User = Depends(current_user)):
    return route_command(payload.command)


@router.post("/vax/run")
def vax_run(payload: RunPayload, user: User = Depends(current_user),
             db: Session = Depends(get_db)):
    return _run(lambda: svc.run(
        db, user, command=payload.command, text=payload.text,
        steps=payload.steps, envelope=payload.envelope))


@router.post("/vax/requests/{request_id}/execute")
def vax_execute(request_id: str, payload: ExecutePayload,
                 user: User = Depends(current_user),
                 db: Session = Depends(get_db)):
    return _run(lambda: svc.approve_and_execute(
        db, user, request_id, text=payload.text,
        envelope=payload.envelope))


@router.get("/vax/requests")
def vax_requests(limit: int = 30, user: User = Depends(current_user),
                  db: Session = Depends(get_db)):
    return {"requests": svc.list_requests(db, user, limit)}


@router.get("/vax/stats")
def vax_stats(user: User = Depends(current_user),
               db: Session = Depends(get_db)):
    return svc.stats(db, user)
