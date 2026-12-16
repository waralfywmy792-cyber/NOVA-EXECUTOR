"""Quick Reply endpoints: instant replies, templates, speed stats.

Audit events carry intent, source and duration only -- never the
request text or the reply body.
"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from nova_api.db import get_db
from nova_api.models import AuditEvent, User
from nova_api.services import quickreply as svc
from nova_api.services.dependencies import current_user

router = APIRouter()


class ReplyPayload(BaseModel):
    text: str = Field(min_length=1, max_length=svc.MAX_TEXT_CHARS)
    name: str = Field(default="", max_length=60)


class TemplatePayload(BaseModel):
    slug: str = Field(min_length=2, max_length=60)
    intent: str = Field(default="", max_length=60)
    language: str = Field(default="ar", max_length=2)
    title: str = Field(min_length=1, max_length=160)
    body: str = Field(min_length=1, max_length=2000)
    keywords: list[str] = Field(min_length=1, max_length=svc.MAX_KEYWORDS)
    enabled: bool = True


def _audit(db: Session, user: User, event: str, details: dict) -> None:
    db.add(AuditEvent(user_id=user.id, event_type=event, details=details))
    db.commit()


@router.post("/quickreply/reply")
def reply(payload: ReplyPayload, user: User = Depends(current_user),
          db: Session = Depends(get_db)):
    """Answer a repeated request instantly, or flag it for the AI path."""
    try:
        result = svc.quick_reply(db, user, payload.text, payload.name)
    except svc.QuickReplyError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    _audit(db, user, "quickreply.reply", {
        "intent": result["intent"], "source": result["source"],
        "cached": result["cached"], "duration_ms": result["duration_ms"],
    })
    return result


@router.post("/quickreply/detect")
def detect(payload: ReplyPayload, user: User = Depends(current_user)):
    """Intent detection only; nothing is stored or answered."""
    try:
        return svc.detect_intent(payload.text)
    except svc.QuickReplyError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/quickreply/catalog")
def catalog(user: User = Depends(current_user)):
    return {"intents": svc.builtin_catalog(),
            "shortcuts": svc.SHORTCUTS}


@router.get("/quickreply/templates")
def templates(user: User = Depends(current_user),
              db: Session = Depends(get_db)):
    return {"templates": svc.list_templates(db, user)}


@router.put("/quickreply/templates")
def save_template(payload: TemplatePayload,
                  user: User = Depends(current_user),
                  db: Session = Depends(get_db)):
    try:
        saved = svc.save_template(db, user, payload.model_dump())
    except svc.QuickReplyError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    _audit(db, user, "quickreply.template.saved",
           {"slug": saved["slug"], "intent": saved["intent"],
            "language": saved["language"]})
    return {"template": saved}


@router.delete("/quickreply/templates/{slug}")
def delete_template(slug: str, user: User = Depends(current_user),
                    db: Session = Depends(get_db)):
    if not svc.delete_template(db, user, slug):
        raise HTTPException(status_code=404, detail="Template not found.")
    _audit(db, user, "quickreply.template.deleted", {"slug": slug})
    return {"deleted": slug}


@router.get("/quickreply/stats")
def stats(user: User = Depends(current_user),
          db: Session = Depends(get_db)):
    return svc.stats(db, user)


@router.post("/quickreply/cache/clear")
def clear_cache(user: User = Depends(current_user),
                db: Session = Depends(get_db)):
    removed = svc.CACHE.clear_user(user.id)
    _audit(db, user, "quickreply.cache.cleared", {"removed": removed})
    return {"removed": removed}
