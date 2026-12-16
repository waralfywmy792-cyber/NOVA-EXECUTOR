from pathlib import Path
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from nova_api.config import settings
from nova_api.routes.health import router as health_router
from nova_api.routes.tasks import router as tasks_router
from nova_api.routes.plans import router as plans_router
from nova_api.routes.chat import router as chat_router

app = FastAPI(title=settings.app_name, version="0.3.0", description="NOVA multi-agent task planning and AI chat API")
app.include_router(health_router, tags=["system"])
app.include_router(tasks_router, prefix="/v1", tags=["tasks"])
app.include_router(plans_router, prefix="/v1", tags=["planning"])
app.include_router(chat_router, prefix="/v1", tags=["AI chat"])

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
app.mount("/web", StaticFiles(directory=WEB_DIR), name="web")

@app.get("/", include_in_schema=False)
def dashboard():
    return FileResponse(WEB_DIR / "index.html")
