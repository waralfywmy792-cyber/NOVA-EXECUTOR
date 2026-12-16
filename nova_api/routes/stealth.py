"""Stealth endpoints: scan, redact, and manage the owner's privacy policy.

Responses and audit events carry categories, masks, and fingerprints
only -- never the sensitive values themselves.
"""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from nova_api.db import get_db
from nova_api.models import AuditEvent, StealthPolicy, User
from nova_api.services import stealth as svc
from nova_api.services.dependencies import current_user

router = APIRouter()


class TextPayload(BaseModel):
    text: str = Field(min_length=1, max_length=20000)


class PolicyPayload(BaseModel):
    policy: dict


class VerifyPayload(BaseModel):
    value: str = Field(min_length=1, max_length=500)
    fingerprint: str = Field(min_length=3, max_length=80)


def _policy(db: Session, user: User) -> dict:
    row = db.get(StealthPolicy, user.id)
    return svc.validate_policy(row.policy if row else None)


def _audit(db: Session, user: User, event: str, details: dict) -> None:
    db.add(AuditEvent(user_id=user.id, event_type=event, details=details))
    db.commit()


@router.get("/stealth/policy")
def read_policy(user: User = Depends(current_user),
                db: Session = Depends(get_db)):
    return {"policy": _policy(db, user), "schema": svc.policy_schema()}


@router.put("/stealth/policy")
def update_policy(payload: PolicyPayload,
                  user: User = Depends(current_user),
                  db: Session = Depends(get_db)):
    try:
        policy = svc.validate_policy(payload.policy)
    except svc.StealthPolicyError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    row = db.get(StealthPolicy, user.id)
    if row is None:
        row = StealthPolicy(user_id=user.id, policy=policy)
        db.add(row)
    else:
        row.policy = policy
        row.updated_at = datetime.now(timezone.utc)
    _audit(db, user, "stealth.policy.updated", {
        "enabled": policy["enabled"],
        "mask_style": policy["mask_style"],
        "custom_terms": len(policy["custom_terms"]),
    })
    return {"policy": policy}


@router.post("/stealth/scan")
def scan_text(payload: TextPayload, user: User = Depends(current_user),
              db: Session = Depends(get_db)):
    result = svc.stealth_report(payload.text, _policy(db, user))
    _audit(db, user, "stealth.scan", {"counts": result["counts"]})
    return result


@router.post("/stealth/redact")
def redact_text(payload: TextPayload, user: User = Depends(current_user),
                db: Session = Depends(get_db)):
    result = svc.stealth_report(payload.text, _policy(db, user))
    _audit(db, user, "stealth.redact", {"counts": result["counts"]})
    return result


@router.post("/stealth/redact-data")
def redact_data(payload: dict, user: User = Depends(current_user),
                db: Session = Depends(get_db)):
    cleaned = svc.redact_mapping(payload, _policy(db, user))
    _audit(db, user, "stealth.redact_data", {"keys": sorted(payload)[:20]})
    return {"data": cleaned}


@router.post("/stealth/verify")
def verify_value(payload: VerifyPayload,
                 user: User = Depends(current_user)):
    return {"match": svc.verify_fingerprint(payload.value,
                                            payload.fingerprint)}
