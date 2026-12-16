"""Radar endpoints: status sweep, thresholds, and the event log.

Every response is scoped to the signed-in owner and carries counts and
states only. Scans and threshold changes are written to the audit log.
"""
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from nova_api.db import get_db
from nova_api.models import AuditEvent, User
from nova_api.services import radar as svc
from nova_api.services.dependencies import current_user

router = APIRouter()


class ThresholdsPayload(BaseModel):
    thresholds: dict


def _audit(db: Session, user: User, event: str, details: dict) -> None:
    db.add(AuditEvent(user_id=user.id, event_type=event, details=details))
    db.commit()


@router.get("/radar/status")
def radar_status(user: User = Depends(current_user),
                 db: Session = Depends(get_db)):
    """Read-only sweep: no events recorded, no notifications sent."""
    return svc.scan(db, user, record=False)


@router.post("/radar/scan")
def radar_scan(user: User = Depends(current_user),
               db: Session = Depends(get_db)):
    """Sweep and record alert events (and notify per owner settings)."""
    result = svc.scan(db, user, record=True)
    _audit(db, user, "radar.scan", {
        "status": result["health"]["status"],
        "score": result["health"]["score"],
        "alerts": [a["code"] for a in result["alerts"]],
    })
    return result


@router.get("/radar/thresholds")
def read_thresholds(user: User = Depends(current_user),
                    db: Session = Depends(get_db)):
    return {"thresholds": svc.get_thresholds(db, user),
            "defaults": svc.DEFAULT_THRESHOLDS}


@router.put("/radar/thresholds")
def update_thresholds(payload: ThresholdsPayload,
                      user: User = Depends(current_user),
                      db: Session = Depends(get_db)):
    try:
        thresholds = svc.save_thresholds(db, user, payload.thresholds)
    except svc.RadarThresholdError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    _audit(db, user, "radar.thresholds.updated",
           {"keys": sorted(payload.thresholds)})
    return {"thresholds": thresholds}


@router.get("/radar/events")
def radar_events(limit: int = Query(default=50, ge=1, le=200),
                 unacknowledged_only: bool = False,
                 user: User = Depends(current_user),
                 db: Session = Depends(get_db)):
    return {"events": svc.list_events(db, user, limit, unacknowledged_only)}


@router.post("/radar/events/{event_id}/ack")
def radar_ack(event_id: str, user: User = Depends(current_user),
              db: Session = Depends(get_db)):
    event = svc.acknowledge(db, user, event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="Radar event not found.")
    _audit(db, user, "radar.event.acknowledged", {"code": event["code"]})
    return {"event": event}
