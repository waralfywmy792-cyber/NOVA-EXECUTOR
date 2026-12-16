"""Code View endpoints: list, view, search -- read-only, audited.

There is deliberately no POST/PUT/DELETE that touches a file here:
شوف بس متلمسش.  Audit events carry paths and counts only, never
file contents or search text.
"""
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from nova_api.db import get_db
from nova_api.models import AuditEvent, User
from nova_api.services import codeview as svc
from nova_api.services.dependencies import current_user

router = APIRouter()


def _audit(db: Session, user: User, event: str, details: dict) -> None:
    db.add(AuditEvent(user_id=user.id, event_type=event,
                      details=details))
    db.commit()


def _run(action):
    try:
        return action()
    except svc.CodeViewError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.get("/codeview/stats")
def codeview_stats(user: User = Depends(current_user)):
    return svc.stats()


@router.get("/codeview/files")
def codeview_files(prefix: str = Query(default="", max_length=200),
                   user: User = Depends(current_user),
                   db: Session = Depends(get_db)):
    result = _run(lambda: svc.list_files(prefix))
    _audit(db, user, "codeview.list",
           {"prefix": prefix[:80], "total": result["total"]})
    return result


@router.get("/codeview/file")
def codeview_file(path: str = Query(min_length=1, max_length=300),
                  start_line: int = Query(default=1, ge=1),
                  max_lines: int = Query(default=400, ge=1, le=400),
                  user: User = Depends(current_user),
                  db: Session = Depends(get_db)):
    try:
        result = svc.view_file(path, start_line, max_lines)
    except svc.CodeViewError as exc:
        _audit(db, user, "codeview.refused", {"path": path[:120]})
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    _audit(db, user, "codeview.view",
           {"path": result["path"],
            "redacted_total": result["redacted_total"]})
    return result


@router.get("/codeview/search")
def codeview_search(q: str = Query(min_length=2, max_length=120),
                    user: User = Depends(current_user),
                    db: Session = Depends(get_db)):
    result = _run(lambda: svc.search(q))
    _audit(db, user, "codeview.search", {"total": result["total"]})
    return result
