"""Download or restore the signed-in user's workspace data."""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from nova_api.db import get_db
from nova_api.models import AuditEvent, User
from nova_api.services import data_portability as svc
from nova_api.services.dependencies import current_user
from nova_api.services.notifications import notify

router = APIRouter()


@router.get("/data/export")
def export_data(user: User = Depends(current_user),
                db: Session = Depends(get_db)):
    data = svc.export_workspace(db, user)
    db.add(AuditEvent(user_id=user.id, event_type="data.exported",
                      details={"memories": len(data["memories"]),
                               "tasks": len(data["tasks"])}))
    db.commit()
    return data


@router.post("/data/import")
def import_data(payload: dict, user: User = Depends(current_user),
                db: Session = Depends(get_db)):
    try:
        result = svc.import_workspace(db, user, payload)
    except svc.ImportError_ as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.add(AuditEvent(user_id=user.id, event_type="data.imported",
                      details=result))
    notify(db, user.id, "Data import finished",
           f"Added {result['memories_added']} memories.", kind="system")
    db.commit()
    return result


@router.get("/data/export/summary")
def export_summary(user: User = Depends(current_user),
                   db: Session = Depends(get_db)):
    return svc.export_summary(db, user)


@router.post("/data/import/validate")
def validate_import(payload: dict, user: User = Depends(current_user)):
    try:
        return svc.validate_import_payload(payload)
    except svc.ImportError_ as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
