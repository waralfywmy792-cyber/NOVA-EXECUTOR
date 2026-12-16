from fastapi import APIRouter
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from nova_api.config import settings
from nova_api.db import engine

router = APIRouter()

@router.get("/health")
def health():
    return {"status":"ok","service":settings.app_name}

@router.get("/ready")
def readiness():
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        return {"status":"ready","database":"connected"}
    except SQLAlchemyError:
        return {"status":"not_ready","database":"unavailable"}
