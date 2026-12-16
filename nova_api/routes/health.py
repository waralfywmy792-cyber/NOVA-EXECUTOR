from fastapi import APIRouter
from nova_api.config import settings

router = APIRouter()

@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": settings.app_name}

@router.get("/ready")
def readiness() -> dict[str, str]:
    return {"status": "ready", "database": "not_configured"}
