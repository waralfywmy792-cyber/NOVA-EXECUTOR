"""Read and update the signed-in user's settings."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from nova_api.db import get_db
from nova_api.models import AuditEvent, User
from nova_api.services import preferences as svc
from nova_api.services.dependencies import current_user
from nova_api.services.notifications import notify

router = APIRouter()


class PreferenceUpdate(BaseModel):
    values: dict


@router.get("/preferences")
def read_preferences(user: User = Depends(current_user),
                     db: Session = Depends(get_db)):
    return {"preferences": svc.get_preferences(db, user)}


@router.get("/preferences/schema")
def read_preference_schema(user: User = Depends(current_user)):
    return {"schema": svc.preference_schema()}


@router.post("/preferences/reset")
def reset_preferences(user: User = Depends(current_user),
                      db: Session = Depends(get_db)):
    before = svc.get_preferences(db, user)
    updated = svc.reset_preferences(db, user)
    db.add(AuditEvent(user_id=user.id, event_type="preferences.reset",
                      details={"changed": sorted(svc.preference_diff(before, updated))}))
    db.commit()
    return {"preferences": updated,
            "changed": svc.preference_diff(before, updated)}


@router.put("/preferences")
def write_preferences(payload: PreferenceUpdate,
                      user: User = Depends(current_user),
                      db: Session = Depends(get_db)):
    before = svc.get_preferences(db, user)
    try:
        updated = svc.update_preferences(db, user, payload.values)
    except svc.PreferenceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.add(AuditEvent(user_id=user.id, event_type="preferences.updated",
                      details={"keys": sorted(payload.values)}))
    if updated.get("notifications_enabled"):
        notify(db, user.id, "Settings updated",
               "Your NOVA preferences were saved.", kind="system")
    db.commit()
    return {"preferences": updated,
            "changed": svc.preference_diff(before, updated)}
