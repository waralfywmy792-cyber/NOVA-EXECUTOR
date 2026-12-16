"""Notification endpoints, always scoped to the signed-in user."""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from nova_api.db import get_db
from nova_api.models import User
from nova_api.services import notifications as svc
from nova_api.services.dependencies import current_user

router = APIRouter()


@router.get("/notifications")
def list_notifications(unread_only: bool = False, limit: int = 50,
                       offset: int = 0, kind: str | None = None,
                       q: str | None = None,
                       user: User = Depends(current_user),
                       db: Session = Depends(get_db)):
    return svc.list_notifications(
        db, user, unread_only=unread_only, limit=limit, offset=offset,
        kind=kind, query_text=q)


@router.get("/notifications/stats")
def notification_stats(user: User = Depends(current_user),
                       db: Session = Depends(get_db)):
    return svc.notification_stats(db, user)


@router.post("/notifications/read-kind/{kind}")
def read_kind(kind: str, user: User = Depends(current_user),
              db: Session = Depends(get_db)):
    return {"marked_read": svc.mark_kind_read(db, user, kind)}


@router.delete("/notifications/read")
def delete_read(user: User = Depends(current_user),
                db: Session = Depends(get_db)):
    return {"deleted": svc.delete_read_notifications(db, user)}


@router.post("/notifications/read-all")
def read_all(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return {"marked_read": svc.mark_all_read(db, user)}


@router.post("/notifications/{note_id}/read")
def read_one(note_id: str, user: User = Depends(current_user),
             db: Session = Depends(get_db)):
    note = svc.mark_read(db, user, note_id)
    if note is None:
        raise HTTPException(status_code=404, detail="Notification not found.")
    return svc.public(note)


@router.delete("/notifications/{note_id}", status_code=204)
def delete_one(note_id: str, user: User = Depends(current_user),
               db: Session = Depends(get_db)):
    if not svc.delete_notification(db, user, note_id):
        raise HTTPException(status_code=404, detail="Notification not found.")
    return None
