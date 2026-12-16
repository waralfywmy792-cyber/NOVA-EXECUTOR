"""Authenticated runtime and workspace metrics for the signed-in user."""
from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from nova_api.db import get_db
from nova_api.models import User
from nova_api.services import metrics as svc
from nova_api.services.dependencies import current_user

router = APIRouter()


@router.get("/metrics")
def metrics(user: User = Depends(current_user), db: Session = Depends(get_db)):
    try:
        db.execute(text("SELECT 1"))
        database = "connected"
    except SQLAlchemyError:
        database = "unavailable"
    return {
        "runtime": svc.runtime_snapshot(),
        "database": database,
        "workspace": svc.user_totals(db, user),
    }
