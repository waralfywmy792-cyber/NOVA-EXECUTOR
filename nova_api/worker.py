"""Database-backed NOVA worker with bounded retries and cancellation checks."""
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

def _runtime(task: Task) -> dict:
    return dict((task.plan or {}).get("_runtime", {}))

def _save_runtime(task: Task, **changes) -> dict:
    runtime = {**_runtime(task), **changes}
    task.plan = {**(task.plan or {}), "_runtime": runtime}
    return runtime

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
        attempt = int(_runtime(task).get("attempt", 0)) + 1
        _save_runtime(task, attempt=attempt, progress=10, stage="starting")
        db.add(AuditEvent(user_id=task.user_id, task_id=task_id,
                          event_type="task.worker.claimed", details={"attempt":attempt}))
        db.commit()
        retry_delay = 0.0
        try:
            if settings.ai_provider.casefold() not in {"openai", "openai_compatible"}:
                raise AIProviderNotConfigured("Worker AI provider is not configured.")
            secret = db.scalar(select(VaultSecret).where(
                VaultSecret.user_id == task.user_id,
                VaultSecret.provider == settings.ai_provider,
                VaultSecret.label == "default", VaultSecret.is_active.is_(True)
            ))
            api_key = decrypt_secret(secret.encrypted_value) if secret else settings.ai_api_key
            if not api_key:
                raise AIProviderNotConfigured("No provider key is configured for this task.")
            _save_runtime(task, progress=35, stage="agent_analysis")
            db.commit()
            result = await run_agent_pipeline(task.instruction, api_key=api_key)
            db.refresh(task)
            if task.status == "cancelled":
                log.info("Task %s was cancelled while the provider was running", task_id)
                return True
            task.result = result
            task.status = "completed"
            _save_runtime(task, progress=100, stage="completed")
            event_type = "task.analysis.completed"
            details = {"pipeline":result["pipeline"],"agents":[x["key"] for x in result["agents"]]}
        except AIProviderNotConfigured as exc:
            db.refresh(task)
            if task.status == "cancelled":
                return True
            task.status = "failed"
            _save_runtime(task, progress=0, stage="configuration_error")
            event_type = "task.analysis.failed"
            details = {"reason":"provider_not_configured"}
            log.warning("Task %s could not run: %s", task_id, exc)
        except AIProviderError as exc:
            db.refresh(task)
            if task.status == "cancelled":
                return True
            if attempt < settings.worker_max_attempts:
                task.status = "scheduled"
                _save_runtime(task, progress=0, stage="retry_wait")
                retry_delay = settings.worker_retry_base_seconds * (2 ** (attempt - 1))
                event_type = "task.analysis.retry_scheduled"
                details = {"reason":"provider_error","attempt":attempt,
                           "max_attempts":settings.worker_max_attempts,"retry_delay_seconds":retry_delay}
                log.warning("Task %s provider attempt %s failed; retrying: %s", task_id, attempt, exc)
            else:
                task.status = "failed"
                _save_runtime(task, progress=0, stage="provider_error")
                event_type = "task.analysis.failed"
                details = {"reason":"provider_error","attempt":attempt}
                log.warning("Task %s exhausted provider retries: %s", task_id, exc)
        except Exception:
            db.refresh(task)
            if task.status == "cancelled":
                return True
            task.status = "failed"
            _save_runtime(task, progress=0, stage="internal_error")
            event_type = "task.analysis.failed"
            details = {"reason":"internal_error","attempt":attempt}
            log.exception("Task %s failed unexpectedly", task_id)
        task.started_at = None
        db.add(AuditEvent(user_id=task.user_id, task_id=task.id, event_type=event_type, details=details))
        db.commit()
        if retry_delay:
            await asyncio.sleep(retry_delay)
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
