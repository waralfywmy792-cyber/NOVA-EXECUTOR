import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from vax_api.config import settings
from vax_api.db import initialize_database
from vax_api.routes.health import router as health_router
from vax_api.routes.tasks import router as tasks_router
from vax_api.routes.plans import router as plans_router
from vax_api.routes.chat import router as chat_router
from vax_api.routes.chat_image import router as chat_image_router
from vax_api.routes.auth import router as auth_router
from vax_api.routes.approvals import router as approvals_router
from vax_api.routes.vault import router as vault_router
from vax_api.routes.tools import router as tools_router
from vax_api.routes.sandbox import router as sandbox_router
from vax_api.routes.memory import router as memory_router
from vax_api.routes.dispatch import router as dispatch_router
from vax_api.routes.browser import router as browser_router
from vax_api.routes.notifications import router as notifications_router
from vax_api.routes.preferences import router as preferences_router
from vax_api.routes.metrics import router as metrics_router
from vax_api.routes.data_portability import router as data_router
from vax_api.routes.stealth import router as stealth_router
from vax_api.routes.radar import router as radar_router
from vax_api.routes.quickreply import router as quickreply_router
from vax_api.routes.crypto import router as crypto_router
from vax_api.routes.vax import router as vax_router
from vax_api.routes.trial import router as trial_router
from vax_api.routes.codeview import router as codeview_router
from vax_api.routes.scan_modes import router as scan_modes_router
from vax_api.routes.termux import router as termux_router
from vax_api.services.metrics import record_request

@asynccontextmanager
async def lifespan(app: FastAPI):
    initialize_database()
    yield

OPENAPI_TAGS = [
    {"name": "system", "description": "Health, readiness and service information."},
    {"name": "authentication", "description": "Accounts, sessions and recovery."},
    {"name": "AI chat", "description": "Conversations with long-term memory context."},
    {"name": "tasks", "description": "Task intake, planning and worker execution."},
    {"name": "planning", "description": "Multi-agent plan previews and risk scoring."},
    {"name": "approvals", "description": "Human approvals and the audit trail."},
    {"name": "vault", "description": "Encrypted provider secrets, metadata only."},
    {"name": "tools", "description": "Permissioned tool registry."},
    {"name": "sandbox", "description": "Restricted code sandbox."},
    {"name": "memory", "description": "Long-term memory search and summary."},
    {"name": "dispatch", "description": "Multi-agent dispatch tracking."},
    {"name": "browser", "description": "Approval-gated read-only page fetching."},
    {"name": "notifications", "description": "In-app notifications."},
    {"name": "preferences", "description": "Per-user settings."},
    {"name": "metrics", "description": "Runtime and workspace metrics."},
    {"name": "data", "description": "Export and import of the owner's data."},
    {"name": "stealth", "description": "Privacy redaction of secrets and personal data."},
    {"name": "radar", "description": "Health monitoring, thresholds and alerts."},
    {"name": "quickreply", "description": "Instant stored replies and templates."},
    {"name": "crypto", "description": "Per-user encryption keys, envelopes and rotation."},
    {"name": "vax", "description": "VAX core: system registry, routing, composite pipelines."},
    {"name": "trial", "description": "10-minute trial countdown, automatic lock, activation."},
    {"name": "codeview", "description": "Read-only code viewing: allowlist, redacted, no writes."},
    {"name": "scan modes", "description": "Training lab versus real company with written permission."},
]

app = FastAPI(title=settings.app_name, version="0.6.0",
              description="VAX task planning, persistent accounts, approvals, encrypted secrets, and AI chat API",
              openapi_tags=OPENAPI_TAGS,
              lifespan=lifespan)

@app.middleware("http")
async def security_headers(request: Request, call_next):
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            too_big = int(declared) > settings.max_request_bytes
        except ValueError:
            too_big = True
        if too_big:
            return JSONResponse(status_code=413, content={"detail": "Request body too large."})
    started = time.monotonic()
    response = await call_next(request)
    duration_ms = (time.monotonic() - started) * 1000
    record_request(request.method, response.status_code,
                   duration_ms=duration_ms)
    response.headers["X-Request-ID"] = (
        request.headers.get("x-request-id") or uuid.uuid4().hex)[:64]
    response.headers["X-Response-Time-Ms"] = f"{duration_ms:.1f}"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'self'"
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    if request.url.path.startswith("/v1/"):
        response.headers["Cache-Control"] = "no-store"
        response.headers["Vary"] = "Authorization"
    return response

app.include_router(health_router, tags=["system"])
app.include_router(tasks_router, prefix="/v1", tags=["tasks"])
app.include_router(plans_router, prefix="/v1", tags=["planning"])
app.include_router(chat_router, prefix="/v1", tags=["AI chat"])
app.include_router(chat_image_router, prefix="/v1", tags=["AI chat"])
app.include_router(auth_router, prefix="/v1", tags=["authentication"])
app.include_router(approvals_router, prefix="/v1", tags=["approvals"])
app.include_router(vault_router, prefix="/v1", tags=["vault"])
app.include_router(tools_router, prefix="/v1", tags=["tools"])
app.include_router(sandbox_router, prefix="/v1", tags=["sandbox"])
app.include_router(memory_router, prefix="/v1", tags=["memory"])
app.include_router(dispatch_router, prefix="/v1", tags=["dispatch"])
app.include_router(browser_router, prefix="/v1", tags=["browser"])
app.include_router(notifications_router, prefix="/v1", tags=["notifications"])
app.include_router(preferences_router, prefix="/v1", tags=["preferences"])
app.include_router(metrics_router, prefix="/v1", tags=["metrics"])
app.include_router(data_router, prefix="/v1", tags=["data"])
app.include_router(stealth_router, prefix="/v1", tags=["stealth"])
app.include_router(radar_router, prefix="/v1", tags=["radar"])
app.include_router(quickreply_router, prefix="/v1", tags=["quickreply"])
app.include_router(crypto_router, prefix="/v1", tags=["crypto"])
app.include_router(vax_router, prefix="/v1", tags=["vax"])
app.include_router(trial_router, prefix="/v1", tags=["trial"])
app.include_router(codeview_router, prefix="/v1", tags=["codeview"])
app.include_router(scan_modes_router, prefix="/v1", tags=["scan modes"])
app.include_router(termux_router, prefix="/v1", tags=["termux"])

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
app.mount("/web", StaticFiles(directory=WEB_DIR), name="web")

@app.get("/service-worker.js", include_in_schema=False)
def service_worker():
    return FileResponse(WEB_DIR / "service-worker.js", media_type="application/javascript",
                        headers={"Service-Worker-Allowed": "/"})

@app.get("/manifest.webmanifest", include_in_schema=False)
def manifest():
    return FileResponse(WEB_DIR / "manifest.webmanifest", media_type="application/manifest+json")

@app.get("/", include_in_schema=False)
def dashboard():
    return FileResponse(WEB_DIR / "index.html")


@app.get("/api-info", include_in_schema=False)
def api_info():
    """Public service summary: capabilities and counts, never secrets."""
    from vax_api.services.tools import tool_stats

    stats = tool_stats()
    return {
        "service": settings.app_name,
        "version": app.version,
        "environment": settings.environment,
        "tools": stats["total"],
        "tool_categories": [entry["category"] for entry in stats["categories"]],
        "approval_gated_tools": stats["requires_approval"],
        "docs": "/docs",
        "health": "/health",
        "ready": "/ready",
    }
