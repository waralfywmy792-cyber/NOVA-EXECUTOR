"""Scan-mode endpoints: training lab versus real company with permission."""
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from nova_api.db import get_db
from nova_api.models import User
from nova_api.services import scan_modes as svc
from nova_api.services.dependencies import current_user

router = APIRouter()


class AuthorizationPayload(BaseModel):
    company_name: str = Field(min_length=2, max_length=160)
    target: str = Field(min_length=1, max_length=320)
    written_permission_reference: str = Field(min_length=3, max_length=320)
    scope: str = Field(min_length=3, max_length=1000)
    valid_from: datetime
    valid_until: datetime


class RealScanGatePayload(BaseModel):
    target: str = Field(min_length=1, max_length=320)


@router.get("/scan-modes")
def scan_modes(user: User = Depends(current_user)):
    return {"modes": svc.modes()}


@router.get("/scan-authorizations")
def list_scan_authorizations(
    user: User = Depends(current_user), db: Session = Depends(get_db)
):
    return {
        "authorizations": [
            svc.public_authorization(record)
            for record in svc.list_authorizations(db, user)
        ]
    }


@router.post("/scan-authorizations", status_code=201)
def register_scan_authorization(
    payload: AuthorizationPayload,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    try:
        record = svc.register_authorization(
            db,
            user,
            company_name=payload.company_name,
            target=payload.target,
            written_permission_reference=payload.written_permission_reference,
            scope=payload.scope,
            valid_from=payload.valid_from,
            valid_until=payload.valid_until,
        )
    except svc.ScanModeError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return svc.public_authorization(record)


@router.delete("/scan-authorizations/{authorization_id}")
def revoke_scan_authorization(
    authorization_id: str,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    try:
        record = svc.revoke_authorization(db, user, authorization_id)
    except svc.ScanModeError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return svc.public_authorization(record)


@router.post("/scan-modes/real/scan")
def real_scan(
    payload: RealScanGatePayload,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    try:
        result = svc.real_passive_scan(db, user, payload.target)
    except svc.ScanModeError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not result["allowed"]:
        raise HTTPException(status_code=403, detail=result["reply_ar"])
    return result


@router.post("/scan-modes/real/gate")
def real_scan_gate(
    payload: RealScanGatePayload,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    result = svc.real_scan_gate(db, user, payload.target)
    if not result["allowed"]:
        raise HTTPException(status_code=403, detail=result["reply_ar"])
    return result
