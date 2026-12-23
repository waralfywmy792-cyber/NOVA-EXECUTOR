"""Termux bridge endpoints (pairing, poll, queue, status)."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from vax_api.db import get_db
from vax_api.models import User
from vax_api.services import termux_bridge as bridge
from vax_api.services.dependencies import current_user

router = APIRouter()


class PairIn(BaseModel):
    code: str = Field(max_length=32)
    name: str = Field(default="Termux صابر", max_length=80)


class PollIn(BaseModel):
    device_token: str = Field(max_length=128)


class ResultIn(PollIn):
    command_id: str = Field(max_length=64)
    result: str = Field(default="", max_length=8000)


class CommandIn(BaseModel):
    command: str = Field(max_length=32)
    arg: str = Field(default="", max_length=253)


@router.post("/termux/pairing-code")
def pairing_code(user: User = Depends(current_user),
                 db: Session = Depends(get_db)):
    return bridge.create_pairing(db, user)


@router.get("/termux/status")
def termux_status(user: User = Depends(current_user),
                  db: Session = Depends(get_db)):
    return bridge.status(db, user)


@router.post("/termux/command")
def termux_command(payload: CommandIn, user: User = Depends(current_user),
                   db: Session = Depends(get_db)):
    return bridge.queue(db, user, payload.command, payload.arg)


@router.get("/termux/commands/latest")
def termux_latest(user: User = Depends(current_user),
                  db: Session = Depends(get_db)):
    return bridge.latest_command(db, user) or {"status": "none"}


@router.get("/termux/commands/{command_id}")
def termux_command_result(command_id: str,
                          user: User = Depends(current_user),
                          db: Session = Depends(get_db)):
    result = bridge.command_result(db, user, command_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Command not found.")
    return result


@router.post("/termux/pair")
def termux_pair(payload: PairIn, db: Session = Depends(get_db)):
    result = bridge.pair(db, payload.code, payload.name)
    if result is None:
        raise HTTPException(status_code=400,
                            detail="كود الربط غلط أو انتهى.")
    return result


@router.post("/termux/poll")
def termux_poll(payload: PollIn, db: Session = Depends(get_db)):
    result = bridge.poll(db, payload.device_token)
    if result is None:
        raise HTTPException(status_code=401, detail="جهاز مش معروف.")
    return result


@router.post("/termux/result")
def termux_result(payload: ResultIn, db: Session = Depends(get_db)):
    if not bridge.submit_result(db, payload.device_token,
                                payload.command_id, payload.result):
        raise HTTPException(status_code=404, detail="Command not found.")
    return {"ok": True}
