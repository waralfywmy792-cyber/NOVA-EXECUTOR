"""Notification endpoints, always scoped to the signed-in user."""
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from nova_api.db import get_db
from nova_api.models import User
from nova_api.services import notifications as svc
from nova_api.services.dependencies import current_user

router = APIRouter()


@router.get("/notifications")
def list_notifications(unread_only: bool = False, limit: int = 50,
                       offset: int = 0, kind: str | None = None,
                       q: str | None = None, sort: str = "newest",
                       since_hours: int | None = Query(
                           default=None, ge=1, le=24 * 365),
                       user: User = Depends(current_user),
                       db: Session = Depends(get_db)):
    if kind is not None and kind not in svc.KINDS:
        raise HTTPException(
            status_code=422,
            detail=f"kind must be one of {', '.join(sorted(svc.KINDS))}")
    if sort not in ("newest", "oldest"):
        raise HTTPException(status_code=422,
                            detail="sort must be newest or oldest")
    return svc.list_notifications(
        db, user, unread_only=unread_only, limit=limit, offset=offset,
        kind=kind, query_text=q, sort=sort, since_hours=since_hours)


@router.get("/notifications/stats")
def notification_stats(user: User = Depends(current_user),
                       db: Session = Depends(get_db)):
    return svc.notification_stats(db, user)


@router.post("/notifications/read-kind/{kind}")
def read_kind(kind: str, user: User = Depends(current_user),
              db: Session = Depends(get_db)):
    if kind not in svc.KINDS:
        raise HTTPException(
            status_code=422,
            detail=f"kind must be one of {', '.join(sorted(svc.KINDS))}")
    return {"marked_read": svc.mark_kind_read(db, user, kind)}


@router.delete("/notifications/read")
def delete_read(user: User = Depends(current_user),
                db: Session = Depends(get_db)):
    return {"deleted": svc.delete_read_notifications(db, user)}


@router.post("/notifications/read-all")
def read_all(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return {"marked_read": svc.mark_all_read(db, user)}


@router.post("/notifications/{note_id}/read")
def read_one(note_id: str, user: User = Depends(current_user),
             db: Session = Depends(get_db)):
    note = svc.mark_read(db, user, note_id)
    if note is None:
        raise HTTPException(status_code=404, detail="Notification not found.")
    return svc.public(note)


@router.delete("/notifications/{note_id}", status_code=204)
def delete_one(note_id: str, user: User = Depends(current_user),
               db: Session = Depends(get_db)):
    if not svc.delete_notification(db, user, note_id):
        raise HTTPException(status_code=404, detail="Notification not found.")
    return None



class NotificationIdsRequest(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=200)


class NotificationPurgeRequest(BaseModel):
    older_than_days: int = Field(default=90, ge=1, le=3650)
    read_only: bool = True


@router.get("/notifications/unread-summary")
def unread_summary(user: User = Depends(current_user),
                   db: Session = Depends(get_db)):
    return svc.unread_summary(db, user)


@router.get("/notifications/digest")
def notification_digest(hours: int = Query(default=24, ge=1, le=24 * 30),
                        user: User = Depends(current_user),
                        db: Session = Depends(get_db)):
    return svc.notification_digest(db, user, hours=hours)


@router.post("/notifications/bulk-read")
def bulk_read(payload: NotificationIdsRequest,
              user: User = Depends(current_user),
              db: Session = Depends(get_db)):
    return svc.mark_many_read(db, user, payload.ids)


@router.post("/notifications/bulk-delete")
def bulk_delete(payload: NotificationIdsRequest,
                user: User = Depends(current_user),
                db: Session = Depends(get_db)):
    return svc.delete_many_notifications(db, user, payload.ids)


@router.post("/notifications/purge")
def purge(payload: NotificationPurgeRequest,
          user: User = Depends(current_user),
          db: Session = Depends(get_db)):
    return {"deleted": svc.purge_old_notifications(
        db, user, older_than_days=payload.older_than_days,
        read_only=payload.read_only)}


@router.post("/notifications/{note_id}/unread")
def unread_one(note_id: str, user: User = Depends(current_user),
               db: Session = Depends(get_db)):
    note = svc.mark_unread(db, user, note_id)
    if note is None:
        raise HTTPException(status_code=404, detail="Notification not found.")
    return svc.public(note)


# ---------------------------------------------------------------------------
# Priority queue, search/filter, grouping, trends, rules, export.
# Literal paths below never collide with /notifications/{note_id}/read
# or /unread (different second segment), and every handler passes the
# authenticated user into the service, which scopes all queries by
# user_id — one user can never read or mutate another's notifications.
# ---------------------------------------------------------------------------

from datetime import datetime, timezone
from typing import Literal


class NotificationCreate(BaseModel):
    """Create a reminder/notification for yourself."""

    title: str = Field(min_length=1, max_length=160)
    body: str = Field(default="", max_length=2000)
    kind: str = "info"
    dedupe_minutes: int = Field(default=0, ge=0, le=7 * 24 * 60)


class NotificationBulkCreate(BaseModel):
    items: list[NotificationCreate] = Field(min_length=1, max_length=50)


class NotificationFilterRequest(BaseModel):
    kinds: list[str] = Field(default_factory=list, max_length=5)
    read_state: Literal["all", "unread", "read"] = "all"
    q: str = Field(default="", max_length=200)
    min_priority: float = Field(default=0, ge=0, le=200)
    since_hours: int | None = Field(default=None, ge=1, le=24 * 365)
    until_hours_ago: int | None = Field(default=None, ge=0, le=24 * 365)
    sort: Literal["priority", "newest", "oldest", "kind"] = "priority"
    limit: int = Field(default=50, ge=1, le=200)
    offset: int = Field(default=0, ge=0, le=10_000)


class NotificationRule(BaseModel):
    name: str = Field(default="rule", max_length=80)
    kind: str | None = None
    contains: str = Field(default="", max_length=120)
    min_priority: float = Field(default=0, ge=0, le=200)
    action: Literal["mark_read", "delete", "keep"] = "keep"
    unread_only: bool = True


class NotificationRulesRequest(BaseModel):
    rules: list[NotificationRule] = Field(min_length=1, max_length=20)


class MarkFilteredRequest(BaseModel):
    kinds: list[str] = Field(default_factory=list, max_length=5)
    q: str = Field(default="", max_length=200)
    older_than_hours: int | None = Field(default=None, ge=0,
                                         le=24 * 365)


class DeleteFilteredRequest(BaseModel):
    kinds: list[str] = Field(default_factory=list, max_length=5)
    q: str = Field(default="", max_length=200)
    read_only: bool = True


def _check_kinds(kinds: list[str]) -> None:
    unknown = [kind for kind in kinds if kind not in svc.KINDS]
    if unknown:
        raise HTTPException(
            status_code=422,
            detail=f"unknown kinds: {', '.join(unknown)}; expected "
                   f"{', '.join(sorted(svc.KINDS))}")


@router.post("/notifications", status_code=201)
def create_notification(payload: NotificationCreate,
                        user: User = Depends(current_user),
                        db: Session = Depends(get_db)):
    """Create a notification/reminder for the signed-in user only."""
    if payload.kind not in svc.KINDS:
        raise HTTPException(
            status_code=422,
            detail=f"kind must be one of {', '.join(sorted(svc.KINDS))}")
    note = svc.notify(db, user.id, payload.title.strip(),
                      payload.body.strip(), kind=payload.kind,
                      dedupe_minutes=payload.dedupe_minutes)
    db.commit()
    db.refresh(note)
    return svc._enriched(note, datetime.now(timezone.utc))


@router.post("/notifications/bulk-create", status_code=201)
def bulk_create_notifications(payload: NotificationBulkCreate,
                              user: User = Depends(current_user),
                              db: Session = Depends(get_db)):
    """Create up to 50 own notifications in one call."""
    _check_kinds([item.kind for item in payload.items])
    now = datetime.now(timezone.utc)
    created = []
    for item in payload.items:
        note = svc.notify(db, user.id, item.title.strip(),
                          item.body.strip(), kind=item.kind,
                          dedupe_minutes=item.dedupe_minutes)
        created.append(note)
    db.commit()
    views = []
    for note in created:
        db.refresh(note)
        views.append(svc._enriched(note, now))
    return {"created": len(views), "notifications": views}


@router.get("/notifications/search")
def search_notifications(q: str = Query(min_length=1, max_length=200),
                         limit: int = Query(default=50, ge=1, le=200),
                         unread_only: bool = False,
                         user: User = Depends(current_user),
                         db: Session = Depends(get_db)):
    """Ranked title/body search over the caller's notifications."""
    return svc.search_notifications(db, user, q, limit=limit,
                                    unread_only=unread_only)


@router.get("/notifications/priority")
def priority_queue(limit: int = Query(default=50, ge=1, le=200),
                   min_band: Literal["", "low", "normal", "high",
                                     "critical"] = "",
                   user: User = Depends(current_user),
                   db: Session = Depends(get_db)):
    """Unread notifications ordered by explainable priority score."""
    return svc.priority_queue(db, user, limit=limit, min_band=min_band)


@router.post("/notifications/filter")
def filter_notifications(payload: NotificationFilterRequest,
                         user: User = Depends(current_user),
                         db: Session = Depends(get_db)):
    """Multi-condition filter: kinds, read state, text, priority, age."""
    _check_kinds(payload.kinds)
    if (payload.since_hours is not None
            and payload.until_hours_ago is not None
            and payload.until_hours_ago > payload.since_hours):
        raise HTTPException(
            status_code=422,
            detail="until_hours_ago must not exceed since_hours.")
    return svc.filter_notifications(
        db, user, kinds=payload.kinds, read_state=payload.read_state,
        query_text=payload.q, min_priority=payload.min_priority,
        since_hours=payload.since_hours,
        until_hours_ago=payload.until_hours_ago, sort=payload.sort,
        limit=payload.limit, offset=payload.offset)


@router.get("/notifications/groups")
def group_notifications(unread_only: bool = False,
                        limit: int = Query(default=50, ge=1, le=200),
                        user: User = Depends(current_user),
                        db: Session = Depends(get_db)):
    """Repeats collapsed by (kind, title) with counts and latest time."""
    return svc.group_notifications(db, user, unread_only=unread_only,
                                   limit=limit)


@router.get("/notifications/duplicates")
def duplicate_notifications(min_count: int = Query(default=2, ge=2,
                                                   le=100),
                            user: User = Depends(current_user),
                            db: Session = Depends(get_db)):
    """Notification groups repeated at least ``min_count`` times."""
    return svc.duplicate_groups(db, user, min_count=min_count)


@router.get("/notifications/timeline")
def notification_timeline(days: int = Query(default=14, ge=1, le=90),
                          user: User = Depends(current_user),
                          db: Session = Depends(get_db)):
    """Per-day created/read/unread counts (UTC, zero-filled)."""
    return svc.timeline(db, user, days=days)


@router.get("/notifications/trends")
def notification_trends(days: int = Query(default=7, ge=1, le=90),
                        user: User = Depends(current_user),
                        db: Session = Depends(get_db)):
    """Current window vs previous window, per kind."""
    return svc.kind_trends(db, user, days=days)


@router.get("/notifications/read-latency")
def notification_read_latency(user: User = Depends(current_user),
                              db: Session = Depends(get_db)):
    """How long notifications wait before being read, by kind."""
    return svc.read_latency(db, user)


@router.get("/notifications/stale-unread")
def stale_unread_notifications(
        older_than_hours: int = Query(default=72, ge=1, le=24 * 365),
        limit: int = Query(default=50, ge=1, le=200),
        user: User = Depends(current_user),
        db: Session = Depends(get_db)):
    """Unread notifications waiting longer than the threshold."""
    return svc.stale_unread(db, user,
                            older_than_hours=older_than_hours,
                            limit=limit)


@router.post("/notifications/rules/evaluate")
def evaluate_notification_rules(payload: NotificationRulesRequest,
                                user: User = Depends(current_user),
                                db: Session = Depends(get_db)):
    """Dry-run rules: report matches without changing anything."""
    try:
        return svc.evaluate_rules(
            db, user, [rule.model_dump() for rule in payload.rules])
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/notifications/rules/apply")
def apply_notification_rules(payload: NotificationRulesRequest,
                             user: User = Depends(current_user),
                             db: Session = Depends(get_db)):
    """Apply rules in order (first match wins) to own notifications."""
    try:
        return svc.apply_rules(
            db, user, [rule.model_dump() for rule in payload.rules])
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/notifications/mark-filtered-read")
def mark_filtered_read(payload: MarkFilteredRequest,
                       user: User = Depends(current_user),
                       db: Session = Depends(get_db)):
    """Mark read every unread own notification matching the filter."""
    _check_kinds(payload.kinds)
    return svc.mark_filtered_read(
        db, user, kinds=payload.kinds, query_text=payload.q,
        older_than_hours=payload.older_than_hours)


@router.post("/notifications/delete-filtered")
def delete_filtered(payload: DeleteFilteredRequest,
                    user: User = Depends(current_user),
                    db: Session = Depends(get_db)):
    """Delete own notifications matching the filter (read-only default)."""
    _check_kinds(payload.kinds)
    return svc.delete_filtered(db, user, kinds=payload.kinds,
                               read_only=payload.read_only,
                               query_text=payload.q)


@router.get("/notifications/export")
def export_notifications(format: Literal["json", "markdown"] = "json",
                         unread_only: bool = False,
                         limit: int = Query(default=500, ge=1, le=1000),
                         user: User = Depends(current_user),
                         db: Session = Depends(get_db)):
    """Export own notifications as JSON data or a markdown document."""
    now = datetime.now(timezone.utc)
    rows = [note for note in svc._all_own(db, user)
            if not unread_only or note.read_at is None]
    views = [svc._enriched(note, now) for note in rows[:limit]]
    markdown = None
    if format == "markdown":
        lines = ["# Notifications", ""]
        for view in views:
            state = "read" if view["is_read"] else "unread"
            lines += [f"## [{view['kind']}] {view['title']}",
                      f"_{view['created_at']} · {state} · priority "
                      f"{view['priority']['band']}_", ""]
            if view["body"]:
                lines += [view["body"], ""]
        markdown = "\n".join(lines).rstrip() + "\n"
    return {"format": format, "count": len(views),
            "exported_at": now.isoformat(),
            "notifications": views if format == "json" else [],
            "markdown": markdown}


@router.get("/notifications/summary-text")
def notification_summary_text(
        hours: int = Query(default=24, ge=1, le=24 * 30),
        user: User = Depends(current_user),
        db: Session = Depends(get_db)):
    """Arabic one-paragraph inbox summary for the window."""
    digest = svc.notification_digest(db, user, hours=hours)
    queue = svc.priority_queue(db, user, limit=3)
    if digest["total"] == 0:
        text = (f"مفيش إشعارات جديدة في آخر "
                f"{digest['window_hours']} ساعة.")
    else:
        kinds = "، ".join(
            f"{kind}: {count}"
            for kind, count in digest["by_kind"].items() if count)
        text = (f"وصلك {digest['total']} إشعار في آخر "
                f"{digest['window_hours']} ساعة، منهم "
                f"{digest['unread']} لسه متقريش. التوزيع: {kinds}.")
        if queue["notifications"]:
            top = queue["notifications"][0]
            text += (f" أهم إشعار مستنيك: «{top['title']}» "
                     f"(أولوية {top['priority']['band']}).")
    return {"window_hours": digest["window_hours"], "text": text,
            "total": digest["total"], "unread": digest["unread"],
            "by_band": queue["by_band"]}


@router.get("/notifications/quiet-hours")
def quiet_hours(hour: int = Query(ge=0, le=23),
                start_hour: int = Query(default=22, ge=0, le=23),
                end_hour: int = Query(default=7, ge=0, le=23),
                user: User = Depends(current_user)):
    """Whether ``hour`` falls in a quiet window (wraps past midnight),
    so clients can hold non-urgent notifications until it ends."""
    if start_hour == end_hour:
        quiet = False
    elif start_hour < end_hour:
        quiet = start_hour <= hour < end_hour
    else:
        quiet = hour >= start_hour or hour < end_hour
    return {"hour": hour, "start_hour": start_hour,
            "end_hour": end_hour, "quiet": quiet,
            "deliver_now": not quiet}


@router.get("/notifications/{note_id}")
def get_notification(note_id: str, user: User = Depends(current_user),
                     db: Session = Depends(get_db)):
    """One own notification with its priority explanation."""
    note = next((row for row in svc._all_own(db, user)
                 if row.id == note_id), None)
    if note is None:
        raise HTTPException(status_code=404,
                            detail="Notification not found.")
    return svc._enriched(note, datetime.now(timezone.utc))


@router.post("/notifications/{note_id}/duplicate", status_code=201)
def duplicate_notification(note_id: str,
                           user: User = Depends(current_user),
                           db: Session = Depends(get_db)):
    """Copy an own notification as a fresh unread reminder."""
    source = next((row for row in svc._all_own(db, user)
                   if row.id == note_id), None)
    if source is None:
        raise HTTPException(status_code=404,
                            detail="Notification not found.")
    note = svc.notify(db, user.id, source.title, source.body,
                      kind=source.kind)
    db.commit()
    db.refresh(note)
    return svc._enriched(note, datetime.now(timezone.utc))


@router.get("/notifications/kind/summary")
def notification_kind_summary(user: User = Depends(current_user),
                              db: Session = Depends(get_db)):
    """Per-kind inbox state: totals, unread, latest, oldest unread."""
    now = datetime.now(timezone.utc)
    rows = svc._all_own(db, user)
    summary = {}
    for kind in sorted(svc.KINDS):
        own = [note for note in rows if note.kind == kind]
        unread = [note for note in own if note.read_at is None]
        summary[kind] = {
            "total": len(own),
            "unread": len(unread),
            "read": len(own) - len(unread),
            "latest_at": (own[0].created_at.isoformat()
                          if own and own[0].created_at else None),
            "latest_title": own[0].title if own else None,
            "oldest_unread_age_hours": (
                round(svc._age_hours(unread[-1], now), 2)
                if unread else None),
            "max_unread_priority": (
                max(svc.priority_score(note, now=now)["score"]
                    for note in unread) if unread else None),
        }
    return {"kinds": summary,
            "total": len(rows),
            "unread": sum(item["unread"] for item in summary.values())}


@router.get("/notifications/inbox/health")
def notification_health(user: User = Depends(current_user),
                        db: Session = Depends(get_db)):
    """Inbox health score: unread load, stale alerts, critical count.

    100 is a clear inbox; each unread, stale (>72h) and critical
    notification subtracts points, floored at 0, with the reasons
    spelled out so the score is explainable, not magic.
    """
    queue = svc.priority_queue(db, user, limit=200)
    stale = svc.stale_unread(db, user, older_than_hours=72, limit=200)
    critical = queue["by_band"].get("critical", 0)
    high = queue["by_band"].get("high", 0)
    unread = queue["total_unread"]
    score = max(0, 100 - min(40, unread * 2) - min(30, stale["total"] * 5)
                - min(30, critical * 10 + high * 3))
    reasons = []
    if unread:
        reasons.append(f"{unread} unread notifications")
    if stale["total"]:
        reasons.append(f"{stale['total']} unread for over 72 hours")
    if critical:
        reasons.append(f"{critical} critical-priority notifications")
    if not reasons:
        reasons.append("inbox is clear")
    label = ("excellent" if score >= 90 else "good" if score >= 70
             else "busy" if score >= 40 else "overloaded")
    return {"score": score, "label": label, "unread": unread,
            "stale_unread": stale["total"], "critical": critical,
            "high": high, "by_band": queue["by_band"],
            "reasons": reasons}


@router.post("/notifications/remind-stale", status_code=201)
def remind_stale_notifications(
        older_than_hours: int = Query(default=72, ge=1, le=24 * 365),
        user: User = Depends(current_user),
        db: Session = Depends(get_db)):
    """Create one reminder summarizing stale unread notifications.

    Returns ``created: false`` (and creates nothing) when there is
    nothing stale, so clients can call it on a schedule safely.
    """
    stale = svc.stale_unread(db, user,
                             older_than_hours=older_than_hours, limit=5)
    if stale["total"] == 0:
        return {"created": False, "stale_unread": 0,
                "notification": None}
    titles = "، ".join(f"«{row['title']}»"
                        for row in stale["notifications"][:3])
    note = svc.notify(
        db, user.id,
        f"عندك {stale['total']} إشعار قديم لسه متقريش",
        f"أهمهم: {titles}. راجعهم من قائمة الأولويات.",
        kind="system", dedupe_minutes=24 * 60)
    db.commit()
    db.refresh(note)
    return {"created": True, "stale_unread": stale["total"],
            "notification": svc._enriched(
                note, datetime.now(timezone.utc))}
