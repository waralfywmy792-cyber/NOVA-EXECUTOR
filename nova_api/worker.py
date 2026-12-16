"""Database-backed NOVA worker. Run separately from the web API process."""
import asyncio
import logging
from datetime import datetime, timezone, timedelta
from sqlalchemy import select, update
from nova_api.config import settings
from nova_api.db import SessionLocal, initialize_database
from nova_api.models import Task, VaultSecret, AuditEvent
from nova_api.services.vault import decrypt_secret
from nova_api.services.llm import AIProviderNotConfigured, AIProviderError
from nova_api.agents.runtime import run_agent_pipeline

log = logging.getLogger("nova.worker")

def recover_stale_tasks() -> int:
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=settings.worker_stale_minutes)
    with SessionLocal() as db:
        result = db.execute(
            update(Task)
            .where(Task.status == "running", Task.started_at < cutoff)
            .values(status="scheduled", started_at=None)
        )
        db.commit()
        return int(result.rowcount or 0)

async def process_next_task() -> bool:
    """Atomically claim and process one scheduled analysis task."""
    with SessionLocal() as db:
        task_id = db.scalar(
            select(Task.id).where(Task.status == "scheduled")
            .order_by(Task.created_at.asc()).limit(1)
        )
        if task_id is None:
            return False
        now = datetime.now(timezone.utc)
        claimed = db.execute(
            update(Task)
            .where(Task.id == task_id, Task.status == "scheduled")
            .values(status="running", started_at=now)
            .execution_options(synchronize_session=False)
        )
        if claimed.rowcount != 1:
            db.rollback()
            return False
        task = db.get(Task, task_id)
        db.add(AuditEvent(user_id=task.user_id, task_id=task_id, event_type="task.worker.claimed", details={}))
        db.commit()
        try:
            if settings.ai_provider.casefold() not in {"openai", "openai_compatible"}:
                raise AIProviderNotConfigured("Worker AI provider is not configured.")
            secret = db.scalar(select(VaultSecret).where(
                VaultSecret.user_id == task.user_id,
                VaultSecret.provider == settings.ai_provider,
                VaultSecret.label == "default"
            ))
            api_key = decrypt_secret(secret.encrypted_value) if secret else settings.ai_api_key
            if not api_key:
                raise AIProviderNotConfigured("No provider key is configured for this task.")
            result = await run_agent_pipeline(task.instruction, api_key=api_key)
            task.result = result
            task.status = "completed"
            event_type = "task.analysis.completed"
            details = {"pipeline":result["pipeline"],"agents":[x["key"] for x in result["agents"]]}
        except AIProviderNotConfigured as exc:
            task.status = "failed"
            event_type = "task.analysis.failed"
            details = {"reason":"provider_not_configured"}
            log.warning("Task %s could not run: %s", task_id, exc)
        except AIProviderError as exc:
            task.status = "failed"
            event_type = "task.analysis.failed"
            details = {"reason":"provider_error"}
            log.warning("Task %s provider failed: %s", task_id, exc)
        except Exception:
            task.status = "failed"
            event_type = "task.analysis.failed"
            details = {"reason":"internal_error"}
            log.exception("Task %s failed unexpectedly", task_id)
        task.started_at = None
        db.add(AuditEvent(user_id=task.user_id, task_id=task.id, event_type=event_type, details=details))
        db.commit()
        return True

async def run_worker() -> None:
    logging.basicConfig(level=settings.log_level)
    initialize_database()
    recovered = recover_stale_tasks()
    if recovered:
        log.warning("Re-queued %s stale task(s) after worker restart", recovered)
    log.info("NOVA worker started; poll interval %.1fs", settings.worker_poll_seconds)
    while True:
        try:
            worked = await process_next_task()
        except Exception:
            log.exception("Worker loop recovered from an unexpected error")
            worked = False
        if not worked:
            await asyncio.sleep(settings.worker_poll_seconds)

if __name__ == "__main__":
    asyncio.run(run_worker())
