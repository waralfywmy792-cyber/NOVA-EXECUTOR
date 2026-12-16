"""Database-backed NOVA worker.

Queue rules: highest priority first, then oldest; a task only runs when its
available_at time has passed (retry backoff lives in the database, not in a
sleeping process); claiming is atomic; progress and stage are persisted at
every step; cancellation is honoured before the result is stored; stale
running tasks are re-queued, or failed once attempts are exhausted.
"""
import asyncio
import hashlib
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, or_, select, update

from nova_api.agents.runtime import run_agent_pipeline
from nova_api.config import settings
from nova_api.db import SessionLocal, initialize_database
from nova_api.models import AuditEvent, Task, VaultSecret
from nova_api.services.llm import AIProviderError, AIProviderNotConfigured
from nova_api.services.vault import decrypt_secret

log = logging.getLogger("nova.worker")


# ---------------------------------------------------------------------------
# Retry / priority policy (pure functions, unit-tested directly)
# ---------------------------------------------------------------------------

# A waiting task slowly gains effective priority so a stream of urgent
# tasks cannot starve background work forever: +1 per aging interval,
# capped.  The stored priority never changes; only claim order does.
AGING_INTERVAL_MINUTES = 10
AGING_MAX_BOOST = 5


def retry_delay_seconds(attempt: int, jitter_key: str | None = None) -> float:
    """Exponential backoff with a hard cap: base * 2^(attempt-1).

    With ``jitter_key`` (usually the task id) a deterministic 0-25% extra
    is added so tasks that failed together do not retry in lockstep,
    while the same task always gets the same delay for a given attempt.
    """
    delay = settings.worker_retry_base_seconds * (2 ** max(0, attempt - 1))
    delay = min(delay, settings.worker_retry_max_seconds)
    if jitter_key:
        digest = hashlib.sha256(
            f"{jitter_key}:{attempt}".encode()).digest()
        fraction = int.from_bytes(digest[:2], "big") / 65535
        delay = min(delay * (1 + 0.25 * fraction),
                    settings.worker_retry_max_seconds)
    return delay


def retry_schedule(max_attempts: int | None = None) -> list[float]:
    """Delay before each retry, for display in docs/UI."""
    attempts = max_attempts or settings.worker_max_attempts
    return [retry_delay_seconds(attempt)
            for attempt in range(1, max(1, attempts))]


def should_retry(attempt: int, *, retryable: bool = True,
                 max_attempts: int | None = None) -> bool:
    """True when another attempt is allowed after ``attempt`` failures."""
    limit = max_attempts or settings.worker_max_attempts
    return bool(retryable) and 1 <= attempt < limit


def next_retry_at(attempt: int, task_id: str | None = None,
                  now: datetime | None = None) -> datetime:
    base = now or datetime.now(timezone.utc)
    return base + timedelta(
        seconds=retry_delay_seconds(attempt, jitter_key=task_id))


def classify_failure(exc: BaseException) -> dict:
    """Failure kind + whether retrying can plausibly help.

    Configuration problems and unexpected bugs fail fast (retrying the
    identical run would fail identically); provider errors are transient
    and get the backoff schedule.
    """
    if isinstance(exc, AIProviderNotConfigured):
        return {"kind": "provider_not_configured", "retryable": False}
    if isinstance(exc, AIProviderError):
        return {"kind": "provider_error", "retryable": True}
    return {"kind": "internal_error", "retryable": False}


def effective_priority(task, now: datetime | None = None) -> int:
    """Stored priority plus the anti-starvation aging boost."""
    priority = int(getattr(task, "priority", 0) or 0)
    created = getattr(task, "created_at", None)
    if created is None:
        return priority
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    waited = ((now or datetime.now(timezone.utc)) - created).total_seconds()
    boost = int(waited // (AGING_INTERVAL_MINUTES * 60))
    return priority + max(0, min(AGING_MAX_BOOST, boost))


def queue_snapshot(db=None) -> dict:
    """Queue depth by state, for health checks and dashboards."""
    own = db is None
    session = SessionLocal() if own else db
    try:
        now = datetime.now(timezone.utc)
        counts = dict(session.execute(
            select(Task.status, func.count())
            .where(Task.status.in_(
                ("scheduled", "running", "queued", "awaiting_approval")))
            .group_by(Task.status)).all())
        ready = session.scalar(select(func.count()).select_from(Task).where(
            Task.status == "scheduled",
            or_(Task.available_at.is_(None), Task.available_at <= now))) or 0
        stale_cutoff = now - timedelta(minutes=settings.worker_stale_minutes)
        stale = session.scalar(select(func.count()).select_from(Task).where(
            Task.status == "running", Task.started_at < stale_cutoff)) or 0
        next_available = session.scalar(select(func.min(Task.available_at))
                                        .where(Task.status == "scheduled",
                                               Task.available_at > now))
        return {
            "queued": counts.get("queued", 0),
            "awaiting_approval": counts.get("awaiting_approval", 0),
            "scheduled": counts.get("scheduled", 0),
            "scheduled_ready": ready,
            "scheduled_waiting": counts.get("scheduled", 0) - ready,
            "running": counts.get("running", 0),
            "stale_running": stale,
            "next_available_at": (next_available.isoformat()
                                  if next_available else None),
            "max_attempts": settings.worker_max_attempts,
            "retry_schedule_seconds": retry_schedule(),
        }
    finally:
        if own:
            session.close()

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


# How many ready tasks compete on effective (aged) priority per claim.
_CLAIM_WINDOW = 50


def _claim_next(db) -> Task | None:
    now = datetime.now(timezone.utc)
    candidates = db.scalars(
        select(Task)
        .where(Task.status == "scheduled",
               or_(Task.available_at.is_(None), Task.available_at <= now))
        .order_by(Task.priority.desc(), Task.created_at.asc())
        .limit(_CLAIM_WINDOW)
    ).all()
    if not candidates:
        return None
    # Highest effective priority wins; ties go to the oldest task.
    def _aware(value):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    best = max(candidates, key=lambda task: (
        effective_priority(task, now),
        -_aware(task.created_at).timestamp()))
    task_id = best.id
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
            details = {"reason": classify_failure(exc)["kind"],
                           "attempt": attempt, "retryable": False}
            log.warning("Task %s could not run: %s", task_id, exc)
        except AIProviderError as exc:
            db.refresh(task)
            if task.status == "cancelled":
                return True
            if should_retry(attempt, retryable=True):
                delay = retry_delay_seconds(attempt, jitter_key=str(task_id))
                task.status = "scheduled"
                task.available_at = next_retry_at(attempt, str(task_id))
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
            details = {"reason": "internal_error", "attempt": attempt,
                           "retryable": False}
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
