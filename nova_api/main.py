from fastapi import FastAPI
from nova_api.config import settings
from nova_api.routes.health import router as health_router
from nova_api.routes.tasks import router as tasks_router

app = FastAPI(title=settings.app_name, version="0.1.0", description="Secure multi-agent task execution API")
app.include_router(health_router, tags=["system"])
app.include_router(tasks_router, prefix="/v1", tags=["tasks"])
