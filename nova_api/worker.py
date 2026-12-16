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
import time
from collections import Counter
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, or_, select, update

from nova_api.agents.runtime import run_agent_pipeline
from nova_api.config import settings
from nova_api.db import SessionLocal, initialize_database
from nova_api.models import AuditEvent, Task, UserPreference, VaultSecret
from nova_api.services.llm import AIProviderError, AIProviderNotConfigured
from nova_api.services.notifications import notify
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

    Configuration problems, auth/bad-request provider errors and
    unexpected bugs fail fast (retrying the identical run would fail
    identically); transient provider errors (rate limit, timeout,
    unavailable) and network timeouts get the backoff schedule.  The
    provider layer already classifies its errors, so its ``retryable``
    flag and ``category`` are honoured instead of guessed here.
    """
    if isinstance(exc, AIProviderNotConfigured):
        return {"kind": "provider_not_configured", "retryable": False,
                "category": getattr(exc, "category", "not_configured"),
                "retry_after": None}
    if isinstance(exc, AIProviderError):
        return {"kind": "provider_error",
                "retryable": bool(getattr(exc, "retryable", False)),
                "category": getattr(exc, "category", "provider_error"),
                "retry_after": getattr(exc, "retry_after", None)}
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return {"kind": "network_error", "retryable": True,
                "category": "network", "retry_after": None}
    return {"kind": "internal_error", "retryable": False,
            "category": "internal", "retry_after": None}


def retry_delay_for_failure(attempt: int, exc: BaseException,
                            task_id: str | None = None) -> float:
    """Backoff delay, never shorter than a provider's Retry-After."""
    delay = retry_delay_seconds(attempt, jitter_key=task_id)
    retry_after = classify_failure(exc).get("retry_after")
    if retry_after:
        delay = max(delay, min(float(retry_after),
                               settings.worker_retry_max_seconds))
    return delay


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
        oldest_scheduled = session.scalar(
            select(func.min(Task.created_at))
            .where(Task.status == "scheduled"))
        oldest_running = session.scalar(
            select(func.min(Task.started_at))
            .where(Task.status == "running"))
        priority_rows = session.execute(
            select(Task.priority, func.count())
            .where(Task.status == "scheduled")
            .group_by(Task.priority)).all()

        def _age_seconds(moment) -> float | None:
            if moment is None:
                return None
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone.utc)
            return round(max(0.0, (now - moment).total_seconds()), 1)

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
            "oldest_scheduled_age_seconds": _age_seconds(oldest_scheduled),
            "oldest_running_age_seconds": _age_seconds(oldest_running),
            "scheduled_by_priority": {
                str(priority): count
                for priority, count in sorted(priority_rows)},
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


def recover_stale_tasks(now: datetime | None = None,
                        dry_run: bool = False) -> int:
    """Re-queue stale running tasks; fail those out of attempts.

    ``dry_run`` only counts what would be recovered, changing nothing;
    ``now`` is injectable so the cutoff is testable without sleeping.
    """
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    cutoff = moment - timedelta(minutes=settings.worker_stale_minutes)
    recovered = 0
    with SessionLocal() as db:
        stale = db.scalars(select(Task).where(
            Task.status == "running", Task.started_at < cutoff)).all()
        if dry_run:
            return len(stale)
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


def _notify_task_outcome(db, task: Task, *, completed: bool) -> None:
    """Tell the owner a task finished, unless they turned that off.

    Both the master notification switch and the task-specific one are
    honoured; the notification joins the caller's transaction so it is
    stored exactly when the final task state is.
    """
    row = db.scalar(select(UserPreference).where(
        UserPreference.user_id == task.user_id))
    values = row.values if row is not None and isinstance(
        row.values, dict) else {}
    if values.get("notifications_enabled", True) is False:
        return
    if values.get("task_notifications", True) is False:
        return
    preview = " ".join(str(task.instruction or "").split())[:120]
    if completed:
        notify(db, task.user_id, "Task completed",
               f"Analysis finished for: {preview}", kind="task")
    else:
        notify(db, task.user_id, "Task failed",
               f"Analysis could not finish for: {preview}", kind="task")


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
            failure = classify_failure(exc)
            if should_retry(attempt, retryable=failure["retryable"]):
                delay = retry_delay_for_failure(attempt, exc, str(task_id))
                task.status = "scheduled"
                task.available_at = datetime.now(timezone.utc) + timedelta(
                    seconds=delay)
                _set_progress(task, 0, "retry_wait")
                event_type = "task.analysis.retry_scheduled"
                details = {"reason": "provider_error",
                           "category": failure["category"],
                           "attempt": attempt,
                           "max_attempts": settings.worker_max_attempts,
                           "retry_delay_seconds": delay,
                           "available_at": task.available_at.isoformat()}
                log.warning("Task %s provider attempt %s failed; retry in %.0fs",
                            task_id, attempt, delay)
            else:
                task.status = "failed"
                _set_progress(task, 0, "provider_error")
                event_type = "task.analysis.failed"
                details = {"reason": "provider_error",
                           "category": failure["category"],
                           "attempt": attempt,
                           "retryable": failure["retryable"]}
                log.warning("Task %s failed (%s): %s",
                            task_id, failure["category"], exc)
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
        if task.status in ("completed", "failed"):
            _notify_task_outcome(db, task,
                                 completed=task.status == "completed")
        db.add(AuditEvent(user_id=task.user_id, task_id=task.id,
                          event_type=event_type, details=details))
        db.commit()
        return True


def preview_claim_order(limit: int = 20, db=None) -> list[dict]:
    """Ready scheduled tasks in the order the worker would claim them.

    Internal/diagnostic view (task ids and scheduling facts only, no
    instructions or owners); aging is applied exactly as in claiming.
    """
    own = db is None
    session = SessionLocal() if own else db
    try:
        now = datetime.now(timezone.utc)
        rows = session.scalars(
            select(Task).where(
                Task.status == "scheduled",
                or_(Task.available_at.is_(None),
                    Task.available_at <= now))
            .order_by(Task.priority.desc(), Task.created_at.asc())
            .limit(_CLAIM_WINDOW)).all()

        def _aware(value):
            return value if value.tzinfo else value.replace(
                tzinfo=timezone.utc)

        ordered = sorted(rows, key=lambda task: (
            -effective_priority(task, now),
            _aware(task.created_at).timestamp()))
        return [{
            "task_id": task.id,
            "priority": int(task.priority or 0),
            "effective_priority": effective_priority(task, now),
            "attempts": int(task.attempts or 0),
            "age_seconds": round(max(
                0.0, (now - _aware(task.created_at)).total_seconds()), 1),
        } for task in ordered[:max(1, min(limit, _CLAIM_WINDOW))]]
    finally:
        if own:
            session.close()


def failure_summary(hours: int = 24, db=None) -> dict:
    """Recent task failures/retries grouped by recorded reason."""
    own = db is None
    session = SessionLocal() if own else db
    try:
        since = datetime.now(timezone.utc) - timedelta(
            hours=max(1, min(hours, 24 * 30)))
        rows = session.scalars(select(AuditEvent).where(
            AuditEvent.event_type.in_(
                ("task.analysis.failed", "task.analysis.retry_scheduled",
                 "task.analysis.completed")),
            AuditEvent.created_at >= since)).all()
        by_reason: Counter = Counter()
        counts: Counter = Counter()
        for row in rows:
            counts[row.event_type] += 1
            if row.event_type != "task.analysis.completed":
                details = row.details or {}
                by_reason[str(details.get("category")
                              or details.get("reason") or "unknown")] += 1
        return {
            "window_hours": max(1, min(hours, 24 * 30)),
            "completed": counts.get("task.analysis.completed", 0),
            "failed": counts.get("task.analysis.failed", 0),
            "retries_scheduled": counts.get(
                "task.analysis.retry_scheduled", 0),
            "by_reason": dict(by_reason.most_common()),
        }
    finally:
        if own:
            session.close()


def worker_health(db=None) -> dict:
    """One-glance worker state for dashboards and readiness checks."""
    snapshot = queue_snapshot(db)
    problems = []
    if snapshot["stale_running"]:
        problems.append("stale_running_tasks")
    oldest = snapshot.get("oldest_scheduled_age_seconds")
    if oldest is not None and oldest > 3600 and snapshot["scheduled_ready"]:
        problems.append("ready_tasks_waiting_over_an_hour")
    return {
        "status": "degraded" if problems else "ok",
        "problems": problems,
        "queue": snapshot,
        "config": {
            "poll_seconds": settings.worker_poll_seconds,
            "stale_minutes": settings.worker_stale_minutes,
            "max_attempts": settings.worker_max_attempts,
            "retry_base_seconds": settings.worker_retry_base_seconds,
            "retry_max_seconds": settings.worker_retry_max_seconds,
            "aging_interval_minutes": AGING_INTERVAL_MINUTES,
            "aging_max_boost": AGING_MAX_BOOST,
        },
        "failures_24h": failure_summary(24, db=db),
    }


async def drain_queue(max_tasks: int = 50,
                      max_seconds: float = 60.0) -> dict:
    """Process ready work until empty, capped by count and wall time."""
    deadline = time.monotonic() + max(0.1, min(max_seconds, 3600.0))
    processed = 0
    stopped = "empty"
    while processed < max(1, min(max_tasks, 500)):
        if time.monotonic() >= deadline:
            stopped = "time_limit"
            break
        if not await process_next_task():
            stopped = "empty"
            break
        processed += 1
    else:
        stopped = "task_limit"
    snapshot = queue_snapshot()
    return {"processed": processed, "stopped_reason": stopped,
            "scheduled_ready": snapshot["scheduled_ready"],
            "scheduled_waiting": snapshot["scheduled_waiting"]}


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


# ---------------------------------------------------------------------------
# Queue-age, stuck-task and retry-plan diagnostics.  Counts and scheduling
# facts only: no instructions, owners or results leave through here.
# ---------------------------------------------------------------------------


def _aware_dt(value):
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def retry_plan_for_task(task, now: datetime | None = None) -> dict:
    """What happens next for one task, without changing it."""
    moment = now or datetime.now(timezone.utc)
    attempts = int(getattr(task, "attempts", 0) or 0)
    status = str(getattr(task, "status", "") or "")
    available = _aware_dt(getattr(task, "available_at", None))
    return {
        "task_id": str(getattr(task, "id", "")),
        "status": status,
        "attempts": attempts,
        "max_attempts": settings.worker_max_attempts,
        "attempts_left": max(0, settings.worker_max_attempts - attempts),
        "will_retry_on_failure": should_retry(max(1, attempts)),
        "next_delay_seconds": (
            retry_delay_seconds(max(1, attempts),
                                jitter_key=str(getattr(task, "id", "")))
            if status in {"scheduled", "running", "failed"} else None),
        "available_at": available.isoformat() if available else None,
        "ready_now": bool(
            status == "scheduled"
            and (available is None or available <= moment)),
        "wait_seconds": (
            max(0.0, (available - moment).total_seconds())
            if available and available > moment else 0.0),
        "effective_priority": effective_priority(task, moment),
    }


def queue_age_report(db=None, now: datetime | None = None) -> dict:
    """Age buckets for scheduled work, so starvation is visible early."""
    own = db is None
    session = SessionLocal() if own else db
    try:
        moment = now or datetime.now(timezone.utc)
        rows = session.scalars(select(Task).where(
            Task.status == "scheduled")).all()
        buckets = {"under_1m": 0, "1m_to_10m": 0, "10m_to_1h": 0,
                   "1h_to_1d": 0, "over_1d": 0}
        ready = waiting = 0
        oldest_age = None
        for row in rows:
            created = _aware_dt(row.created_at)
            age = max(0.0, (moment - created).total_seconds()) \
                if created else 0.0
            oldest_age = age if oldest_age is None else max(oldest_age, age)
            if age < 60:
                buckets["under_1m"] += 1
            elif age < 600:
                buckets["1m_to_10m"] += 1
            elif age < 3600:
                buckets["10m_to_1h"] += 1
            elif age < 86400:
                buckets["1h_to_1d"] += 1
            else:
                buckets["over_1d"] += 1
            available = _aware_dt(row.available_at)
            if available is None or available <= moment:
                ready += 1
            else:
                waiting += 1
        return {
            "scheduled": len(rows),
            "ready": ready,
            "waiting": waiting,
            "age_buckets": buckets,
            "oldest_age_seconds": (
                round(oldest_age, 1) if oldest_age is not None else None),
            "starving": buckets["over_1d"] + buckets["1h_to_1d"],
        }
    finally:
        if own:
            session.close()


def stuck_task_report(db=None, now: datetime | None = None,
                      limit: int = 20) -> dict:
    """Running tasks past the stale threshold, ids and ages only."""
    own = db is None
    session = SessionLocal() if own else db
    try:
        moment = now or datetime.now(timezone.utc)
        cutoff = moment - timedelta(minutes=settings.worker_stale_minutes)
        rows = session.scalars(select(Task).where(
            Task.status == "running")).all()
        stuck = []
        for row in rows:
            started = _aware_dt(row.started_at)
            if started is not None and started <= cutoff:
                stuck.append({
                    "task_id": row.id,
                    "attempts": int(row.attempts or 0),
                    "progress": int(row.progress or 0),
                    "stage": row.stage or "",
                    "running_seconds": round(
                        (moment - started).total_seconds(), 1),
                    "attempts_exhausted": (
                        int(row.attempts or 0)
                        >= settings.worker_max_attempts),
                })
        stuck.sort(key=lambda item: -item["running_seconds"])
        capped = max(1, min(100, int(limit)))
        return {
            "stuck": stuck[:capped],
            "stuck_count": len(stuck),
            "running": len(rows),
            "stale_minutes": settings.worker_stale_minutes,
        }
    finally:
        if own:
            session.close()


def worker_capacity_report(db=None) -> dict:
    """Queue pressure versus configured throughput, for dashboards."""
    snapshot = queue_snapshot(db)
    ages = queue_age_report(db)
    ready = int(snapshot.get("scheduled_ready", 0) or 0)
    # One worker claims one task per poll at best; this is an honest
    # lower bound on drain time, not a promise about task duration.
    drain_seconds = ready * float(settings.worker_poll_seconds)
    pressure = ("idle" if ready == 0 else
                "light" if ready <= 5 else
                "busy" if ready <= 25 else "saturated")
    return {
        "pressure": pressure,
        "scheduled_ready": ready,
        "scheduled_waiting": int(snapshot.get("scheduled_waiting", 0) or 0),
        "running": int(snapshot.get("running", 0) or 0),
        "stale_running": int(snapshot.get("stale_running", 0) or 0),
        "oldest_age_seconds": ages["oldest_age_seconds"],
        "starving": ages["starving"],
        "poll_seconds": settings.worker_poll_seconds,
        "min_drain_seconds": round(drain_seconds, 1),
        "max_attempts": settings.worker_max_attempts,
    }


if __name__ == "__main__":
    asyncio.run(run_worker())
