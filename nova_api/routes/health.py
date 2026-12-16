"""Liveness and readiness probes.

GET /health is liveness only: it answers while the process serves HTTP
and never touches the database, so an orchestrator does not kill a
healthy process during a database outage. GET /ready is readiness: it
runs a real ``SELECT 1``, reports database latency, and returns HTTP 503
when the database is unreachable so load balancers stop sending traffic.

Readiness also reports *configuration* as booleans/counts only (auth
secret set, AI provider chosen, vault key set, integration allowlist
size, email provider chosen). Secret values and host names are never
included. Missing optional configuration is listed under ``degraded``
without failing readiness: the API can still serve accounts, tools,
memory and the sandbox with no AI provider configured.
"""
import time

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from sqlalchemy import inspect, text
from sqlalchemy.exc import SQLAlchemyError

from nova_api.config import settings
from nova_api.db import engine
from nova_api.services.integrations import allowed_hosts

router = APIRouter()

_STARTED = time.monotonic()
VERSION = "0.5.0"


def _uptime_seconds() -> float:
    return round(time.monotonic() - _STARTED, 1)


def _configuration() -> tuple[dict, list[str]]:
    checks = {
        "auth_secret_configured": bool(settings.auth_secret),
        "ai_provider_configured": settings.ai_provider not in ("", "none"),
        "ai_key_configured": bool(settings.ai_api_key),
        "vault_key_configured": bool(settings.vault_encryption_key),
        "integration_hosts_allowlisted": len(allowed_hosts()),
        "email_provider_configured": settings.email_provider not in ("", "none"),
    }
    degraded = []
    if not checks["auth_secret_configured"]:
        degraded.append("auth_secret_missing")
    if not checks["ai_provider_configured"]:
        degraded.append("ai_provider_not_configured")
    if not checks["vault_key_configured"]:
        degraded.append("vault_key_not_configured")
    if checks["integration_hosts_allowlisted"] == 0:
        degraded.append("integration_allowlist_empty")
    if not checks["email_provider_configured"]:
        degraded.append("email_provider_not_configured")
    return checks, degraded


@router.get("/health")
@router.get("/health/live")
def health():
    return {
        "status": "ok",
        "service": settings.app_name,
        "version": VERSION,
        "environment": settings.environment,
        "uptime_seconds": _uptime_seconds(),
    }


@router.get("/ready")
@router.get("/health/ready")
def readiness():
    started = time.perf_counter()
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
            tables = len(inspect(connection).get_table_names())
        database = "connected"
    except SQLAlchemyError:
        database = "unavailable"
        tables = 0
    latency_ms = round((time.perf_counter() - started) * 1000, 2)
    configuration, degraded = _configuration()
    body = {
        "status": "ready" if database == "connected" else "not_ready",
        "service": settings.app_name,
        "version": VERSION,
        "environment": settings.environment,
        "uptime_seconds": _uptime_seconds(),
        "database": database,
        "database_latency_ms": latency_ms,
        "database_tables": tables,
        "configuration": configuration,
        "degraded": degraded,
    }
    if database != "connected":
        return JSONResponse(status_code=503, content=body)
    return body
