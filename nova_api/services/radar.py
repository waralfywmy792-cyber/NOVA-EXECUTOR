"""Radar system: health monitoring for server, database, tasks, agents.

Radar watches only the owner's own workspace plus process-level runtime
counters.  It never probes external hosts and never stores task
instructions or secrets in its events -- only counts, ages and states.
"""
from __future__ import annotations

import time
from collections import Counter
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from nova_api.models import (
    AgentAssignment, Approval, Notification, RadarEvent, RadarThreshold,
    Task, User,
)
from nova_api.services.metrics import runtime_snapshot
from nova_api.services.notifications import notify

DEFAULT_THRESHOLDS = {
    "queue_warn": 10,
    "queue_critical": 50,
    "oldest_queued_warn_minutes": 30,
    "oldest_queued_critical_minutes": 240,
    "failed_24h_warn": 3,
    "failed_24h_critical": 10,
    "stale_running_minutes": 60,
    "pending_approvals_warn": 5,
    "error_rate_warn_percent": 10.0,
    "error_rate_critical_percent": 25.0,
    "db_latency_warn_ms": 250.0,
    "db_latency_critical_ms": 1000.0,
    "unread_notifications_warn": 20,
    "notify_on_alert": True,
}

_LIMITS = {
    "queue_warn": (0, 100000), "queue_critical": (0, 100000),
    "oldest_queued_warn_minutes": (1, 100000),
    "oldest_queued_critical_minutes": (1, 100000),
    "failed_24h_warn": (0, 100000), "failed_24h_critical": (0, 100000),
    "stale_running_minutes": (1, 100000),
    "pending_approvals_warn": (0, 100000),
    "error_rate_warn_percent": (0, 100),
    "error_rate_critical_percent": (0, 100),
    "db_latency_warn_ms": (1, 60000), "db_latency_critical_ms": (1, 60000),
    "unread_notifications_warn": (0, 100000),
}


class RadarThresholdError(ValueError):
    pass


def validate_thresholds(raw) -> dict:
    """Merge owner thresholds over defaults, rejecting anything unsafe."""
    if raw is None:
        return dict(DEFAULT_THRESHOLDS)
    if not isinstance(raw, dict):
        raise RadarThresholdError("thresholds must be an object")
    unknown = set(raw) - set(DEFAULT_THRESHOLDS)
    if unknown:
        raise RadarThresholdError(
            "unknown thresholds: " + ", ".join(sorted(unknown)))
    merged = dict(DEFAULT_THRESHOLDS)
    for key, value in raw.items():
        if key == "notify_on_alert":
            if not isinstance(value, bool):
                raise RadarThresholdError("notify_on_alert must be boolean")
            merged[key] = value
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise RadarThresholdError(f"{key} must be a number")
        low, high = _LIMITS[key]
        if not low <= value <= high:
            raise RadarThresholdError(f"{key} must be between {low} and {high}")
        merged[key] = value
    pairs = [
        ("queue_warn", "queue_critical"),
        ("oldest_queued_warn_minutes", "oldest_queued_critical_minutes"),
        ("failed_24h_warn", "failed_24h_critical"),
        ("error_rate_warn_percent", "error_rate_critical_percent"),
        ("db_latency_warn_ms", "db_latency_critical_ms"),
    ]
    for warn, critical in pairs:
        if merged[warn] > merged[critical]:
            raise RadarThresholdError(f"{warn} must not exceed {critical}")
    return merged


def get_thresholds(db: Session, user: User) -> dict:
    row = db.get(RadarThreshold, user.id)
    return validate_thresholds(row.thresholds if row else None)


def save_thresholds(db: Session, user: User, raw) -> dict:
    thresholds = validate_thresholds(raw)
    row = db.get(RadarThreshold, user.id)
    if row is None:
        db.add(RadarThreshold(user_id=user.id, thresholds=thresholds))
    else:
        row.thresholds = thresholds
        row.updated_at = datetime.now(timezone.utc)
    db.commit()
    return thresholds


def _aware(value):
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _database_probe(db: Session) -> dict:
    started = time.perf_counter()
    try:
        db.execute(text("SELECT 1"))
        status = "connected"
    except SQLAlchemyError:
        db.rollback()
        status = "unavailable"
    return {"status": status,
            "latency_ms": round((time.perf_counter() - started) * 1000, 2)}


def snapshot(db: Session, user: User, now=None) -> dict:
    """One radar sweep over the owner's workspace. Counts only."""
    now = now or datetime.now(timezone.utc)
    tasks = db.scalars(select(Task).where(Task.user_id == user.id)).all()
    by_status = Counter(task.status for task in tasks)
    queued = [t for t in tasks if t.status == "queued"]
    running = [t for t in tasks if t.status == "running"]
    oldest_queued = min((_aware(t.created_at) for t in queued), default=None)
    stale = [t for t in running
             if _aware(t.started_at or t.created_at)
             and _aware(t.started_at or t.created_at) < now - timedelta(minutes=60)]
    day_ago = now - timedelta(hours=24)
    failed_24h = sum(
        1 for t in tasks if t.status == "failed"
        and _aware(t.created_at) and _aware(t.created_at) >= day_ago)
    assignments = db.scalars(select(AgentAssignment).where(
        AgentAssignment.user_id == user.id)).all()
    agent_steps = Counter()
    for assignment in assignments:
        for step in assignment.steps or []:
            if isinstance(step, dict):
                agent_steps[step.get("status", "unknown")] += 1
    pending_approvals = db.scalar(select(func.count()).select_from(Approval).where(
        Approval.user_id == user.id, Approval.decision == "pending")) or 0
    unread = db.scalar(select(func.count()).select_from(Notification).where(
        Notification.user_id == user.id,
        Notification.read_at.is_(None))) or 0
    runtime = runtime_snapshot()
    return {
        "checked_at": now.isoformat(),
        "server": {
            "status": "ok",
            "uptime_seconds": runtime.get("uptime_seconds"),
            "total_requests": runtime.get("total_requests", 0),
            "total_errors": runtime.get("total_errors", 0),
            "error_rate_percent": runtime.get("error_rate_percent", 0),
            "requests_last_minute": runtime.get("requests_last_minute", 0),
            "latency": runtime.get("latency", {}),
        },
        "database": _database_probe(db),
        "tasks": {
            "total": len(tasks),
            "by_status": dict(by_status),
            "failed_last_24h": failed_24h,
            "stale_running": len(stale),
        },
        "queue": {
            "queued": len(queued),
            "running": len(running),
            "oldest_queued_age_minutes": (
                round((now - oldest_queued).total_seconds() / 60, 1)
                if oldest_queued else None),
        },
        "agents": {
            "assignments": len(assignments),
            "assignments_by_status": dict(
                Counter(a.status for a in assignments)),
            "steps_by_status": dict(agent_steps),
        },
        "approvals": {"pending": int(pending_approvals)},
        "notifications": {"unread": int(unread)},
    }


def evaluate(snap: dict, thresholds: dict) -> list[dict]:
    """Turn a snapshot into alerts using the owner's thresholds."""
    t = validate_thresholds(thresholds)
    alerts = []

    def add(code, severity, message_ar, value, limit):
        alerts.append({"code": code, "severity": severity,
                       "message_ar": message_ar, "value": value,
                       "threshold": limit})

    def check(code, value, warn, critical, label_ar):
        if value is None:
            return
        if value >= critical:
            add(code, "critical", f"{label_ar} وصل لحد الخطر", value, critical)
        elif value >= warn:
            add(code, "warning", f"{label_ar} عدى حد التنبيه", value, warn)

    if snap["database"]["status"] != "connected":
        add("database_unavailable", "critical",
            "قاعدة البيانات مش متاحة", snap["database"]["status"], "connected")
    check("db_latency", snap["database"]["latency_ms"],
          t["db_latency_warn_ms"], t["db_latency_critical_ms"],
          "بطء قاعدة البيانات")
    check("queue_size", snap["queue"]["queued"],
          t["queue_warn"], t["queue_critical"], "حجم طابور المهام")
    check("oldest_queued", snap["queue"]["oldest_queued_age_minutes"],
          t["oldest_queued_warn_minutes"],
          t["oldest_queued_critical_minutes"], "عمر أقدم مهمة في الطابور")
    check("failed_24h", snap["tasks"]["failed_last_24h"],
          t["failed_24h_warn"], t["failed_24h_critical"],
          "المهام الفاشلة آخر 24 ساعة")
    if snap["tasks"]["stale_running"]:
        add("stale_running", "warning", "في مهام شغالة من زمان وممكن تكون عالقة",
            snap["tasks"]["stale_running"], t["stale_running_minutes"])
    # Error rate is meaningless on a handful of requests; require a
    # minimum sample before alerting on it.
    if snap["server"].get("total_requests", 0) >= 20:
        check("error_rate", snap["server"]["error_rate_percent"],
              t["error_rate_warn_percent"], t["error_rate_critical_percent"],
              "نسبة أخطاء الخادم")
    if snap["approvals"]["pending"] >= t["pending_approvals_warn"]:
        add("pending_approvals", "warning", "في موافقات كتير مستنية قرارك",
            snap["approvals"]["pending"], t["pending_approvals_warn"])
    if snap["notifications"]["unread"] >= t["unread_notifications_warn"]:
        add("unread_notifications", "warning", "إشعارات غير مقروءة كتير",
            snap["notifications"]["unread"], t["unread_notifications_warn"])
    order = {"critical": 0, "warning": 1}
    return sorted(alerts, key=lambda a: order[a["severity"]])


def health(snap: dict, alerts: list[dict]) -> dict:
    critical = sum(1 for a in alerts if a["severity"] == "critical")
    warning = sum(1 for a in alerts if a["severity"] == "warning")
    score = max(0, 100 - critical * 30 - warning * 10)
    status = "critical" if critical else "warning" if warning else "healthy"
    summary_ar = {
        "healthy": "الرادار مطمئن، كل حاجة شغالة طبيعي",
        "warning": "الرادار شايف تنبيهات محتاجة متابعة",
        "critical": "الرادار شايف خطر محتاج تدخل",
    }[status]
    return {"status": status, "score": score, "summary_ar": summary_ar,
            "critical_alerts": critical, "warning_alerts": warning}


def scan(db: Session, user: User, record: bool = True) -> dict:
    """Sweep, evaluate, optionally record events and notify the owner."""
    thresholds = get_thresholds(db, user)
    snap = snapshot(db, user)
    alerts = evaluate(snap, thresholds)
    result = {"snapshot": snap, "alerts": alerts,
              "health": health(snap, alerts), "thresholds": thresholds}
    if record:
        for alert in alerts:
            db.add(RadarEvent(
                user_id=user.id, code=alert["code"],
                severity=alert["severity"], message=alert["message_ar"],
                details={"value": alert["value"],
                         "threshold": alert["threshold"]}))
        if alerts and thresholds["notify_on_alert"]:
            worst = alerts[0]
            notify(db, user.id, "تنبيه رادار: " + worst["message_ar"],
                   f"عدد التنبيهات {len(alerts)}", kind="radar")
        db.commit()
    return result


def public_event(event: RadarEvent) -> dict:
    return {
        "id": event.id, "code": event.code, "severity": event.severity,
        "message": event.message, "details": event.details or {},
        "created_at": event.created_at.isoformat(),
        "acknowledged_at": (event.acknowledged_at.isoformat()
                            if event.acknowledged_at else None),
    }


def list_events(db: Session, user: User, limit: int = 50,
                unacknowledged_only: bool = False) -> list[dict]:
    query = select(RadarEvent).where(RadarEvent.user_id == user.id)
    if unacknowledged_only:
        query = query.where(RadarEvent.acknowledged_at.is_(None))
    rows = db.scalars(query.order_by(
        RadarEvent.created_at.desc()).limit(max(1, min(limit, 200)))).all()
    return [public_event(row) for row in rows]


def acknowledge(db: Session, user: User, event_id: str):
    event = db.scalar(select(RadarEvent).where(
        RadarEvent.id == event_id, RadarEvent.user_id == user.id))
    if event is None:
        return None
    if event.acknowledged_at is None:
        event.acknowledged_at = datetime.now(timezone.utc)
        db.commit()
    return public_event(event)
