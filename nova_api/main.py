from pathlib import Path
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from nova_api.config import settings
from nova_api.routes.health import router as health_router
from nova_api.routes.tasks import router as tasks_router
from nova_api.routes.plans import router as plans_router
app = FastAPI(title=settings.app_name, version="0.2.0", description="NOVA multi-agent task planning API")
app.include_router(health_router, tags=["system"])
app.include_router(tasks_router, prefix="/v1", tags=["tasks"])
app.include_router(plans_router, prefix="/v1", tags=["planning"])
WEB_DIR = Path(__file__).resolve().parent.parent / "web"
app.mount("/web", StaticFiles(directory=WEB_DIR), name="web")
@app.get("/", include_in_schema=False)
def dashboard():
    return FileResponse(WEB_DIR / "index.html")
