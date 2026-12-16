from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from nova_api.config import settings
from nova_api.db import initialize_database
from nova_api.routes.health import router as health_router
from nova_api.routes.tasks import router as tasks_router
from nova_api.routes.plans import router as plans_router
from nova_api.routes.chat import router as chat_router
from nova_api.routes.auth import router as auth_router
from nova_api.routes.approvals import router as approvals_router
from nova_api.routes.vault import router as vault_router
from nova_api.routes.tools import router as tools_router

@asynccontextmanager
async def lifespan(app: FastAPI):
    initialize_database()
    yield

app = FastAPI(title=settings.app_name, version="0.5.0",
              description="NOVA task planning, persistent accounts, approvals, encrypted secrets, and AI chat API",
              lifespan=lifespan)

@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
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
app.include_router(auth_router, prefix="/v1", tags=["authentication"])
app.include_router(approvals_router, prefix="/v1", tags=["approvals"])
app.include_router(vault_router, prefix="/v1", tags=["vault"])
app.include_router(tools_router, prefix="/v1", tags=["tools"])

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
