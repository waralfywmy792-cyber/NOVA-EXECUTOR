"""Database-backed NOVA worker.

Queue rules: highest priority first, then oldest; a task only runs when its
available_at time has passed (retry backoff lives in the database, not in a
sleeping process); claiming is atomic; progress and stage are persisted at
every step; cancellation is honoured before the result is stored; stale
running tasks are re-queued, or failed once attempts are exhausted.
"""
import asyncio
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, select, update

from nova_api.agents.runtime import run_agent_pipeline
from nova_api.config import settings
from nova_api.db import SessionLocal, initialize_database
from nova_api.models import AuditEvent, Task, VaultSecret
from nova_api.services.llm import AIProviderError, AIProviderNotConfigured
from nova_api.services.vault import decrypt_secret

log = logging.getLogger("nova.worker")


def retry_delay_seconds(attempt: int) -> float:
    """Exponential backoff with a hard cap: base * 2^(attempt-1)."""
    delay = settings.worker_retry_base_seconds * (2 ** max(0, attempt - 1))
    return min(delay, settings.worker_retry_max_seconds)


def _set_progress(task: Task, progress: int, stage: str) -> None:
    task.progress = max(0, min(100, progress))
    task.stage = stage
    runtime = dict((task.plan or {}).get("_runtime", {}))
    runtime.update({"progress": task.progress, "stage": stage,
                    "attempt": task.attempts})
    task.plan = {**(task.plan or {}), "_runtime": runtime}


def recover_stale_tasks() -> int:
    """Re-queue stale running tasks; fail those out of attempts."""
    cutoff = datetime.now(timezone.utc) - timedelta(
        minutes=settings.worker_stale_minutes)
    recovered = 0
    with SessionLocal() as db:
        stale = db.scalars(select(Task).where(
            Task.status == "running", Task.started_at < cutoff)).all()
        for task in stale:
            if task.attempts >= settings.worker_max_attempts:
                task.status = "failed"
                _set_progress(task, 0, "stale_attempts_exhausted")
                event = "task.analysis.failed"
                details = {"reason": "stale_attempts_exhausted",
                           "attempt": task.attempts}
            else:
                task.status = "scheduled"
                task.available_at = None
                _set_progress(task, 0, "recovered_stale")
                event = "task.worker.recovered"
                details = {"attempt": task.attempts}
            task.started_at = None
            db.add(AuditEvent(user_id=task.user_id, task_id=task.id,
                              event_type=event, details=details))
            recovered += 1
        db.commit()
    return recovered


def _claim_next(db) -> Task | None:
    now = datetime.now(timezone.utc)
    task_id = db.scalar(
        select(Task.id)
        .where(Task.status == "scheduled",
               or_(Task.available_at.is_(None), Task.available_at <= now))
        .order_by(Task.priority.desc(), Task.created_at.asc())
        .limit(1)
    )
    if task_id is None:
        return None
    claimed = db.execute(
        update(Task)
        .where(Task.id == task_id, Task.status == "scheduled")
        .values(status="running", started_at=now)
        .execution_options(synchronize_session=False)
    )
    if claimed.rowcount != 1:
        db.rollback()
        return None
    return db.get(Task, task_id)


async def process_next_task() -> bool:
    """Atomically claim and process one scheduled analysis task."""
    with SessionLocal() as db:
        task = _claim_next(db)
        if task is None:
            return False
        task_id = task.id
        task.attempts = int(task.attempts or 0) + 1
        attempt = task.attempts
        _set_progress(task, 10, "starting")
        db.add(AuditEvent(user_id=task.user_id, task_id=task_id,
                          event_type="task.worker.claimed",
                          details={"attempt": attempt,
                                   "priority": task.priority}))
        db.commit()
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
            _set_progress(task, 35, "agent_analysis")
            db.commit()
            result = await run_agent_pipeline(task.instruction, api_key=api_key)
            db.refresh(task)
            if task.status == "cancelled":
                log.info("Task %s was cancelled while the provider was running", task_id)
                return True
            _set_progress(task, 85, "storing_result")
            task.result = result
            task.status = "completed"
            task.available_at = None
            _set_progress(task, 100, "completed")
            event_type = "task.analysis.completed"
            details = {"pipeline": result["pipeline"],
                       "agents": [x["key"] for x in result["agents"]],
                       "attempt": attempt}
        except AIProviderNotConfigured as exc:
            db.refresh(task)
            if task.status == "cancelled":
                return True
            task.status = "failed"
            _set_progress(task, 0, "configuration_error")
            event_type = "task.analysis.failed"
            details = {"reason": "provider_not_configured", "attempt": attempt}
            log.warning("Task %s could not run: %s", task_id, exc)
        except AIProviderError as exc:
            db.refresh(task)
            if task.status == "cancelled":
                return True
            if attempt < settings.worker_max_attempts:
                delay = retry_delay_seconds(attempt)
                task.status = "scheduled"
                task.available_at = datetime.now(timezone.utc) + timedelta(seconds=delay)
                _set_progress(task, 0, "retry_wait")
                event_type = "task.analysis.retry_scheduled"
                details = {"reason": "provider_error", "attempt": attempt,
                           "max_attempts": settings.worker_max_attempts,
                           "retry_delay_seconds": delay,
                           "available_at": task.available_at.isoformat()}
                log.warning("Task %s provider attempt %s failed; retry in %.0fs",
                            task_id, attempt, delay)
            else:
                task.status = "failed"
                _set_progress(task, 0, "provider_error")
                event_type = "task.analysis.failed"
                details = {"reason": "provider_error", "attempt": attempt}
                log.warning("Task %s exhausted provider retries: %s", task_id, exc)
        except Exception:
            db.refresh(task)
            if task.status == "cancelled":
                return True
            task.status = "failed"
            _set_progress(task, 0, "internal_error")
            event_type = "task.analysis.failed"
            details = {"reason": "internal_error", "attempt": attempt}
            log.exception("Task %s failed unexpectedly", task_id)
        task.started_at = None
        db.add(AuditEvent(user_id=task.user_id, task_id=task.id,
                          event_type=event_type, details=details))
        db.commit()
        return True


async def run_worker() -> None:
    logging.basicConfig(level=settings.log_level)
    initialize_database()
    recovered = recover_stale_tasks()
    if recovered:
        log.warning("Recovered %s stale task(s) after worker restart", recovered)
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
