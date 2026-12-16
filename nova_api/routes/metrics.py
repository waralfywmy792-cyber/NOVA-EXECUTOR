"""Authenticated runtime and workspace metrics for the signed-in user.

The response keeps its original runtime/database/workspace blocks and adds
derived, decision-useful views: request error rate, database latency,
task completion ratio, and non-secret summaries of the tool registry,
sandbox limits and outbound integration policy. Nothing here exposes
another user's data, a secret value, or an allowlisted host name.
"""
import csv
import io
import time
from collections import Counter
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from nova_api.db import get_db
from nova_api.models import (
    Approval,
    ChatMessage,
    Conversation,
    MemoryEntry,
    Notification,
    Task,
    User,
)
from nova_api.services import metrics as svc
from nova_api.services.dependencies import current_user
from nova_api.services.integrations import integration_policy
from nova_api.services.policy import (
    MAX_CODE_CHARS,
    MAX_OUTPUT_CHARS,
    MAX_SECONDS,
    MAX_STEPS,
    _clean,
)
from nova_api.services.tools import list_tools

router = APIRouter()


def _tool_summary() -> dict:
    tools = list_tools()
    return {
        "total": len(tools),
        "by_risk": dict(sorted(Counter(t["risk"] for t in tools).items())),
        "by_category": dict(sorted(Counter(t["category"] for t in tools).items())),
        "approval_required": sum(1 for t in tools if t["requires_approval"]),
    }


def _derived(runtime: dict, workspace: dict) -> dict:
    total_requests = runtime.get("total_requests", 0)
    total_errors = sum(runtime.get("errors_by_status", {}).values())
    by_status = workspace.get("tasks_by_status", {})
    finished = sum(by_status.get(status, 0)
                   for status in ("completed", "failed", "cancelled"))
    completed = by_status.get("completed", 0)
    return {
        "total_errors": total_errors,
        "error_rate_percent": (round(total_errors * 100 / total_requests, 2)
                               if total_requests else 0.0),
        "tasks_finished": finished,
        "task_completion_percent": (round(completed * 100 / finished, 2)
                                    if finished else 0.0),
        "attention": {
            "pending_approvals": workspace.get("pending_approvals", 0),
            "unread_notifications": workspace.get("unread_notifications", 0),
        },
    }


@router.get("/metrics")
def metrics(user: User = Depends(current_user), db: Session = Depends(get_db)):
    started = time.perf_counter()
    try:
        db.execute(text("SELECT 1"))
        database = "connected"
    except SQLAlchemyError:
        database = "unavailable"
    latency_ms = round((time.perf_counter() - started) * 1000, 2)
    runtime = svc.runtime_snapshot()
    workspace = svc.user_totals(db, user)
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "runtime": runtime,
        "database": database,
        "database_latency_ms": latency_ms,
        "workspace": workspace,
        "derived": _derived(runtime, workspace),
        "tools": _tool_summary(),
        "sandbox": {
            "max_code_chars": MAX_CODE_CHARS,
            "max_output_chars": MAX_OUTPUT_CHARS,
            "max_steps": MAX_STEPS,
            "max_seconds": MAX_SECONDS,
            "imports_allowed": False,
            "network_allowed": False,
        },
        "integrations": integration_policy(),
    }



@router.get("/metrics/activity")
def metrics_activity(days: int = Query(default=7, ge=1, le=90),
                     user: User = Depends(current_user),
                     db: Session = Depends(get_db)):
    """The caller's own per-day activity counts (UTC days)."""
    return svc.user_activity(db, user, days=days)


@router.get("/metrics/health")
def metrics_health(user: User = Depends(current_user),
                   db: Session = Depends(get_db)):
    """Workspace attention summary plus a compact runtime view."""
    runtime = svc.runtime_snapshot()
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "workspace": svc.workspace_health(db, user),
        "runtime": {key: runtime[key] for key in (
            "uptime_seconds", "total_requests", "error_rate_percent",
            "requests_last_minute", "status_classes", "latency")},
    }

def _group_counts(db: Session, model, column, user: User) -> dict:
    rows = db.execute(select(column, func.count()).where(
        model.user_id == user.id).group_by(column)).all()
    return {str(key): count for key, count in rows}


def _user_insights(db: Session, user: User) -> dict:
    """Decision-useful breakdowns of the caller's own workspace.

    Counts and averages only: task priority/risk mix, memory
    importance and top tags, notification kinds and read ratio,
    conversation depth, approval outcomes, and a 7-day activity
    trend against the previous 7 days.
    """
    totals = svc.user_totals(db, user)
    by_status = totals["tasks_by_status"]
    finished = sum(by_status.get(status, 0)
                   for status in ("completed", "failed", "cancelled"))
    memories = db.scalars(select(MemoryEntry).where(
        MemoryEntry.user_id == user.id)).all()
    tags: Counter = Counter()
    for memory in memories:
        tags.update(str(tag) for tag in (memory.tags or []))
    messages = db.scalar(select(func.count()).select_from(ChatMessage)
                         .join(Conversation,
                               ChatMessage.conversation_id == Conversation.id)
                         .where(Conversation.user_id == user.id)) or 0
    activity = svc.user_activity(db, user, days=14)["series"]
    recent = sum(sum(day[field] for field in
                     ("tasks", "conversations", "messages"))
                 for day in activity[7:])
    previous = sum(sum(day[field] for field in
                       ("tasks", "conversations", "messages"))
                   for day in activity[:7])
    notifications = _group_counts(db, Notification, Notification.kind, user)
    notification_total = sum(notifications.values())
    return {
        "tasks": {
            "total": totals["tasks"], "by_status": by_status,
            "by_risk": _group_counts(db, Task, Task.risk_level, user),
            "by_priority": _group_counts(db, Task, Task.priority, user),
            "finished": finished,
            "completion_percent": (round(
                by_status.get("completed", 0) * 100 / finished, 2)
                if finished else 0.0),
            "average_progress": _clean(float(db.scalar(select(
                func.avg(Task.progress)).where(
                Task.user_id == user.id)) or 0)),
            "average_attempts": _clean(float(db.scalar(select(
                func.avg(Task.attempts)).where(
                Task.user_id == user.id)) or 0)),
        },
        "memories": {
            "total": len(memories),
            "pinned": sum(1 for memory in memories if memory.pinned),
            "average_importance": _clean(
                sum(memory.importance for memory in memories) / len(memories))
            if memories else 0.0,
            "by_importance": dict(sorted(Counter(
                str(memory.importance) for memory in memories).items())),
            "top_tags": [{"tag": tag, "count": count}
                         for tag, count in tags.most_common(10)],
        },
        "conversations": {
            "total": totals["conversations"], "messages": messages,
            "average_messages": _clean(
                messages / totals["conversations"])
            if totals["conversations"] else 0.0,
        },
        "notifications": {
            "total": notification_total, "by_kind": notifications,
            "unread": totals["unread_notifications"],
            "read_percent": (round(
                (notification_total - totals["unread_notifications"])
                * 100 / notification_total, 2)
                if notification_total else 0.0),
        },
        "approvals": {
            "by_decision": _group_counts(db, Approval, Approval.decision,
                                         user),
            "pending": totals["pending_approvals"],
        },
        "activity_trend": {
            "last_7_days": recent, "previous_7_days": previous,
            "change_percent": (round((recent - previous) * 100 / previous, 2)
                               if previous else None),
            "direction": ("up" if recent > previous else
                          "down" if recent < previous else "flat"),
        },
    }

def _health_score(runtime: dict) -> dict:
    """Score runtime health 0-100 from error rate and latency.

    A transparent deduction model: every reason that costs points
    is listed, so the score can be explained rather than trusted.
    """
    score = 100.0
    reasons = []
    error_rate = runtime.get("error_rate_percent", 0.0)
    if error_rate:
        deduction = min(50.0, error_rate * 5)
        score -= deduction
        reasons.append({"factor": "error_rate_percent",
                        "value": error_rate,
                        "points_deducted": round(deduction, 2)})
    latency = runtime.get("latency") or {}
    p95 = latency.get("p95_within_ms")
    if isinstance(p95, (int, float)) and p95 > 250:
        deduction = min(30.0, (p95 - 250) / 100)
        score -= deduction
        reasons.append({"factor": "p95_latency_ms", "value": p95,
                        "points_deducted": round(deduction, 2)})
    classes = runtime.get("status_classes") or {}
    total = runtime.get("total_requests", 0)
    server_errors = classes.get("5xx", 0)
    if total and server_errors:
        share = server_errors * 100 / total
        deduction = min(20.0, share * 4)
        score -= deduction
        reasons.append({"factor": "server_error_share_percent",
                        "value": round(share, 2),
                        "points_deducted": round(deduction, 2)})
    score = round(max(0.0, score), 2)
    grade = ("excellent" if score >= 90 else "good" if score >= 75
             else "degraded" if score >= 50 else "poor")
    return {"score": score, "grade": grade, "reasons": reasons,
            "based_on_requests": total}


_ACTIVITY_FIELDS = ("tasks", "conversations", "messages",
                    "notifications", "audit_events")


def _activity_summary(series: list[dict]) -> dict:
    """Totals, averages, best day and streaks for an activity series."""
    totals = {field: sum(day[field] for day in series)
              for field in _ACTIVITY_FIELDS}
    daily_totals = [(day["date"], sum(day[field]
                                      for field in _ACTIVITY_FIELDS))
                    for day in series]
    active_days = [date for date, total in daily_totals if total > 0]
    best = max(daily_totals, key=lambda item: item[1], default=None)
    quietest = min(daily_totals, key=lambda item: item[1], default=None)
    streak = longest = 0
    for _, total in daily_totals:
        streak = streak + 1 if total > 0 else 0
        longest = max(longest, streak)
    current_streak = 0
    for _, total in reversed(daily_totals):
        if total == 0:
            break
        current_streak += 1
    days = len(series) or 1
    return {
        "days": len(series), "totals": totals,
        "grand_total": sum(totals.values()),
        "daily_average": {field: round(totals[field] / days, 2)
                          for field in _ACTIVITY_FIELDS},
        "active_days": len(active_days),
        "active_percent": round(len(active_days) * 100 / days, 2),
        "best_day": ({"date": best[0], "total": best[1]}
                     if best else None),
        "quietest_day": ({"date": quietest[0], "total": quietest[1]}
                         if quietest else None),
        "longest_active_streak_days": longest,
        "current_active_streak_days": current_streak,
        "busiest_field": (max(totals, key=lambda field: totals[field])
                          if totals else None),
    }


def _compare_periods(series: list[dict], days: int) -> dict:
    """Recent ``days`` against the ``days`` before them, per field."""
    recent, previous = series[-days:], series[-2 * days:-days]
    fields = {}
    for field in _ACTIVITY_FIELDS:
        recent_total = sum(day[field] for day in recent)
        previous_total = sum(day[field] for day in previous)
        fields[field] = {
            "recent": recent_total, "previous": previous_total,
            "change": recent_total - previous_total,
            "change_percent": (round(
                (recent_total - previous_total) * 100 / previous_total, 2)
                if previous_total else None),
            "direction": ("up" if recent_total > previous_total else
                          "down" if recent_total < previous_total
                          else "flat"),
        }
    recent_grand = sum(entry["recent"] for entry in fields.values())
    previous_grand = sum(entry["previous"] for entry in fields.values())
    return {
        "days": days, "fields": fields,
        "recent_total": recent_grand, "previous_total": previous_grand,
        "change_percent": (round(
            (recent_grand - previous_grand) * 100 / previous_grand, 2)
            if previous_grand else None),
        "direction": ("up" if recent_grand > previous_grand else
                      "down" if recent_grand < previous_grand else "flat"),
        "recent_from": recent[0]["date"] if recent else None,
        "recent_to": recent[-1]["date"] if recent else None,
        "previous_from": previous[0]["date"] if previous else None,
        "previous_to": previous[-1]["date"] if previous else None,
    }


@router.get("/metrics/insights")
def metrics_insights(user: User = Depends(current_user),
                     db: Session = Depends(get_db)):
    """Breakdowns: task mix, memory tags, read ratio, activity trend."""
    return {"generated_at": datetime.now(timezone.utc).isoformat(),
            "insights": _user_insights(db, user)}


@router.get("/metrics/runtime")
def metrics_runtime(user: User = Depends(current_user)):
    """Process runtime only, with an explained health score."""
    runtime = svc.runtime_snapshot()
    return {"generated_at": datetime.now(timezone.utc).isoformat(),
            "runtime": runtime, "health": _health_score(runtime),
            "tools": _tool_summary()}


@router.get("/metrics/latency")
def metrics_latency(user: User = Depends(current_user)):
    """Latency distribution with a plain-language reading."""
    runtime = svc.runtime_snapshot()
    latency = runtime["latency"]
    p95 = latency.get("p95_within_ms")
    if not latency.get("samples"):
        reading = "no requests measured yet"
    elif p95 == "over":
        reading = "some requests exceed the largest latency bucket"
    elif isinstance(p95, (int, float)) and p95 <= 100:
        reading = "fast: 95% of requests finish within 100 ms"
    elif isinstance(p95, (int, float)) and p95 <= 500:
        reading = "acceptable: 95% of requests finish within 500 ms"
    else:
        reading = "slow: investigate the slowest endpoints"
    return {"latency": latency, "reading": reading,
            "total_requests": runtime["total_requests"],
            "requests_last_minute": runtime["requests_last_minute"],
            "error_rate_percent": runtime["error_rate_percent"],
            "health": _health_score(runtime)}


@router.get("/metrics/activity/summary")
def metrics_activity_summary(days: int = Query(default=14, ge=1, le=90),
                             user: User = Depends(current_user),
                             db: Session = Depends(get_db)):
    """Activity totals, averages, best day and streaks."""
    activity = svc.user_activity(db, user, days=days)
    return {"summary": _activity_summary(activity["series"]),
            "series": activity["series"]}


@router.get("/metrics/activity/compare")
def metrics_activity_compare(days: int = Query(default=7, ge=1, le=45),
                             user: User = Depends(current_user),
                             db: Session = Depends(get_db)):
    """The last ``days`` days against the ``days`` before them."""
    activity = svc.user_activity(db, user, days=2 * days)
    return {"comparison": _compare_periods(activity["series"], days)}


@router.get("/metrics/workspace")
def metrics_workspace(user: User = Depends(current_user),
                      db: Session = Depends(get_db)):
    """Totals, attention health and insights in one compact view."""
    totals = svc.user_totals(db, user)
    health = svc.workspace_health(db, user)
    insights = _user_insights(db, user)
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "totals": totals,
        "status": health["status"], "attention": health["attention"],
        "task_completion_percent": insights["tasks"]["completion_percent"],
        "notification_read_percent": insights["notifications"]["read_percent"],
        "average_messages_per_conversation":
            insights["conversations"]["average_messages"],
        "top_memory_tags": insights["memories"]["top_tags"],
        "activity_trend": insights["activity_trend"],
    }


@router.get("/metrics/activity.csv")
def metrics_activity_csv(days: int = Query(default=30, ge=1, le=90),
                         user: User = Depends(current_user),
                         db: Session = Depends(get_db)):
    """Per-day activity as a downloadable CSV."""
    activity = svc.user_activity(db, user, days=days)
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["date", *_ACTIVITY_FIELDS, "total"])
    for day in activity["series"]:
        writer.writerow([day["date"],
                         *[day[field] for field in _ACTIVITY_FIELDS],
                         sum(day[field] for field in _ACTIVITY_FIELDS)])
    return Response(
        content=buffer.getvalue(), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition":
                 'attachment; filename="nova-activity.csv"'})


_WEEKDAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday",
                  "Friday", "Saturday", "Sunday")
_WEEKDAY_NAMES_AR = ("الاثنين", "الثلاثاء", "الأربعاء", "الخميس",
                     "الجمعة", "السبت", "الأحد")


@router.get("/metrics/activity/weekdays")
def metrics_activity_weekdays(days: int = Query(default=28, ge=7, le=90),
                              user: User = Depends(current_user),
                              db: Session = Depends(get_db)):
    """Activity aggregated by weekday, to spot weekly rhythms."""
    from datetime import date as _date

    activity = svc.user_activity(db, user, days=days)
    buckets = [{"weekday": name, "weekday_arabic": arabic, "days": 0,
                **{field: 0 for field in _ACTIVITY_FIELDS}, "total": 0}
               for name, arabic in zip(_WEEKDAY_NAMES,
                                       _WEEKDAY_NAMES_AR)]
    for day in activity["series"]:
        bucket = buckets[_date.fromisoformat(day["date"]).weekday()]
        bucket["days"] += 1
        for field in _ACTIVITY_FIELDS:
            bucket[field] += day[field]
            bucket["total"] += day[field]
    for bucket in buckets:
        bucket["daily_average"] = round(
            bucket["total"] / bucket["days"], 2) if bucket["days"] else 0.0
    busiest = max(buckets, key=lambda bucket: bucket["total"])
    quietest = min(buckets, key=lambda bucket: bucket["total"])
    return {"days": days, "weekdays": buckets,
            "busiest_weekday": busiest["weekday"],
            "quietest_weekday": quietest["weekday"],
            "weekend_total": buckets[5]["total"] + buckets[6]["total"],
            "weekday_total": sum(bucket["total"]
                                 for bucket in buckets[:5])}
