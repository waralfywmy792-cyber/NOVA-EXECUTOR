"""In-app notifications: created by the system, read and cleared by the owner."""
from collections import Counter
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from nova_api.models import Notification, User

KINDS = {"info", "approval", "task", "security", "system"}


def notify(db: Session, user_id: str, title: str, body: str = "",
           kind: str = "info", dedupe_minutes: int = 0) -> Notification:
    """Queue a notification for one user. Caller commits.

    With ``dedupe_minutes`` an identical unread notification created
    inside that window is returned instead of piling up a copy (for
    repeated system events like settings saves or worker outcomes).
    """
    safe_kind = kind if kind in KINDS else "info"
    clean_title, clean_body = title[:160], body[:2000]
    if dedupe_minutes > 0:
        since = datetime.now(timezone.utc) - timedelta(
            minutes=min(dedupe_minutes, 7 * 24 * 60))
        existing = db.scalar(select(Notification).where(
            Notification.user_id == user_id,
            Notification.kind == safe_kind,
            Notification.title == clean_title,
            Notification.body == clean_body,
            Notification.read_at.is_(None),
            Notification.created_at >= since,
        ).order_by(Notification.created_at.desc()))
        if existing is not None:
            return existing
    note = Notification(user_id=user_id, kind=safe_kind,
                        title=clean_title, body=clean_body)
    db.add(note)
    return note


def public(note: Notification) -> dict:
    return {
        "id": note.id,
        "kind": note.kind,
        "title": note.title,
        "body": note.body,
        "is_read": note.read_at is not None,
        "created_at": note.created_at.isoformat(),
        "read_at": note.read_at.isoformat() if note.read_at else None,
    }


def list_notifications(db: Session, user: User, unread_only: bool = False,
                       limit: int = 50, offset: int = 0,
                       kind: str | None = None, query_text: str | None = None,
                       sort: str = "newest",
                       since_hours: int | None = None) -> dict:
    query = select(Notification).where(Notification.user_id == user.id)
    if unread_only:
        query = query.where(Notification.read_at.is_(None))
    if kind:
        query = query.where(Notification.kind == (kind if kind in KINDS else "info"))
    if query_text:
        needle = f"%{query_text.strip()[:120]}%"
        query = query.where(or_(Notification.title.ilike(needle),
                                Notification.body.ilike(needle)))
    if since_hours is not None:
        since = datetime.now(timezone.utc) - timedelta(
            hours=max(1, min(since_hours, 24 * 365)))
        query = query.where(Notification.created_at >= since)
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    direction = (Notification.created_at.asc()
                 if sort == "oldest" else Notification.created_at.desc())
    rows = db.scalars(
        query.order_by(direction, Notification.id.desc())
        .offset(max(0, offset)).limit(max(1, min(limit, 200)))
    ).all()
    unread = db.scalar(
        select(func.count()).select_from(Notification).where(
            Notification.user_id == user.id, Notification.read_at.is_(None)
        )
    ) or 0
    return {"notifications": [public(row) for row in rows],
            "unread_count": unread, "total": total,
            "limit": max(1, min(limit, 200)), "offset": max(0, offset)}


def mark_read(db: Session, user: User, note_id: str) -> Notification | None:
    note = db.scalar(select(Notification).where(
        Notification.id == note_id, Notification.user_id == user.id
    ))
    if note is None:
        return None
    if note.read_at is None:
        note.read_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(note)
    return note


def mark_all_read(db: Session, user: User) -> int:
    rows = db.scalars(select(Notification).where(
        Notification.user_id == user.id, Notification.read_at.is_(None)
    )).all()
    now = datetime.now(timezone.utc)
    for row in rows:
        row.read_at = now
    db.commit()
    return len(rows)


def delete_notification(db: Session, user: User, note_id: str) -> bool:
    note = db.scalar(select(Notification).where(
        Notification.id == note_id, Notification.user_id == user.id
    ))
    if note is None:
        return False
    db.delete(note)
    db.commit()
    return True


def notification_stats(db: Session, user: User) -> dict:
    """Counts by kind and read state for the signed-in user only."""
    by_kind = dict(db.execute(
        select(Notification.kind, func.count())
        .where(Notification.user_id == user.id)
        .group_by(Notification.kind)
    ).all())
    total = sum(by_kind.values())
    unread = db.scalar(
        select(func.count()).select_from(Notification).where(
            Notification.user_id == user.id,
            Notification.read_at.is_(None),
        )
    ) or 0
    return {
        "total": total,
        "unread": unread,
        "read": total - unread,
        "by_kind": {kind: by_kind.get(kind, 0) for kind in sorted(KINDS)},
    }


def mark_kind_read(db: Session, user: User, kind: str) -> int:
    """Mark every unread notification of one kind as read."""
    if kind not in KINDS:
        return 0
    rows = db.scalars(select(Notification).where(
        Notification.user_id == user.id,
        Notification.kind == kind,
        Notification.read_at.is_(None),
    )).all()
    now = datetime.now(timezone.utc)
    for row in rows:
        row.read_at = now
    db.commit()
    return len(rows)


def delete_read_notifications(db: Session, user: User) -> int:
    """Delete only notifications the owner has already read."""
    rows = db.scalars(select(Notification).where(
        Notification.user_id == user.id,
        Notification.read_at.is_not(None),
    )).all()
    for row in rows:
        db.delete(row)
    db.commit()
    return len(rows)



def mark_unread(db: Session, user: User, note_id: str) -> Notification | None:
    """Move one own notification back to unread (a reminder to revisit)."""
    note = db.scalar(select(Notification).where(
        Notification.id == note_id, Notification.user_id == user.id))
    if note is None:
        return None
    if note.read_at is not None:
        note.read_at = None
        db.commit()
        db.refresh(note)
    return note


def _own_notifications(db: Session, user: User,
                       note_ids: list[str]) -> list[Notification]:
    wanted = list(dict.fromkeys(str(item) for item in note_ids))[:200]
    if not wanted:
        return []
    return db.scalars(select(Notification).where(
        Notification.id.in_(wanted),
        Notification.user_id == user.id)).all()


def mark_many_read(db: Session, user: User, note_ids: list[str]) -> dict:
    """Mark several own notifications read; report what was missing."""
    rows = _own_notifications(db, user, note_ids)
    now = datetime.now(timezone.utc)
    changed = 0
    for row in rows:
        if row.read_at is None:
            row.read_at = now
            changed += 1
    db.commit()
    requested = len(list(dict.fromkeys(str(i) for i in note_ids)))
    return {"marked_read": changed, "found": len(rows),
            "not_found": requested - len(rows)}


def delete_many_notifications(db: Session, user: User,
                              note_ids: list[str]) -> dict:
    rows = _own_notifications(db, user, note_ids)
    for row in rows:
        db.delete(row)
    db.commit()
    requested = len(list(dict.fromkeys(str(i) for i in note_ids)))
    return {"deleted": len(rows), "not_found": requested - len(rows)}


def purge_old_notifications(db: Session, user: User,
                            older_than_days: int = 90,
                            read_only: bool = True) -> int:
    """Delete own notifications older than the cutoff (read ones by
    default, so an unread alert is never silently thrown away)."""
    cutoff = datetime.now(timezone.utc) - timedelta(
        days=max(1, min(older_than_days, 3650)))
    query = select(Notification).where(
        Notification.user_id == user.id,
        Notification.created_at < cutoff)
    if read_only:
        query = query.where(Notification.read_at.is_not(None))
    rows = db.scalars(query).all()
    for row in rows:
        db.delete(row)
    db.commit()
    return len(rows)


def unread_summary(db: Session, user: User) -> dict:
    """Unread counts by kind plus how long the oldest one has waited."""
    rows = db.scalars(select(Notification).where(
        Notification.user_id == user.id,
        Notification.read_at.is_(None))
        .order_by(Notification.created_at.asc())).all()
    by_kind = Counter(row.kind for row in rows)
    oldest_age = None
    if rows and rows[0].created_at:
        created = rows[0].created_at
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        oldest_age = round(max(
            0.0, (datetime.now(timezone.utc) - created).total_seconds()
            / 3600), 2)
    return {
        "unread": len(rows),
        "by_kind": {kind: by_kind.get(kind, 0) for kind in sorted(KINDS)},
        "oldest_unread_age_hours": oldest_age,
        "newest_unread_at": (rows[-1].created_at.isoformat()
                             if rows and rows[-1].created_at else None),
    }


def notification_digest(db: Session, user: User,
                        hours: int = 24) -> dict:
    """What arrived recently: counts by kind and the latest titles."""
    window = max(1, min(hours, 24 * 30))
    since = datetime.now(timezone.utc) - timedelta(hours=window)
    rows = db.scalars(select(Notification).where(
        Notification.user_id == user.id,
        Notification.created_at >= since)
        .order_by(Notification.created_at.desc()).limit(500)).all()
    by_kind = Counter(row.kind for row in rows)
    return {
        "window_hours": window,
        "total": len(rows),
        "unread": sum(1 for row in rows if row.read_at is None),
        "by_kind": {kind: by_kind.get(kind, 0) for kind in sorted(KINDS)},
        "latest": [{"kind": row.kind, "title": row.title,
                    "is_read": row.read_at is not None,
                    "created_at": row.created_at.isoformat()
                    if row.created_at else None}
                   for row in rows[:10]],
    }


# ---------------------------------------------------------------------------
# Priority, grouping, rules, advanced filtering and summaries.
#
# Everything below stays scoped to one user (every query filters on
# ``user_id``) and is deterministic/local: priority comes from kind,
# urgency words and waiting time; rules are plain dicts the caller
# supplies (no stored rule table), evaluated dry-run first so applying
# them is always an explicit, reported action.
# ---------------------------------------------------------------------------

KIND_WEIGHTS = {"security": 50, "approval": 40, "task": 25,
                "system": 15, "info": 10}
_URGENT_WORDS = (
    "عاجل", "فورا", "بسرعه", "خطر", "تحذير", "فشل", "مرفوض",
    "urgent", "immediately", "warning", "failed", "failure",
    "rejected", "expired", "security", "أمان", "امان",
)
_PRIORITY_BANDS = ((70, "critical"), (45, "high"), (25, "normal"),
                   (0, "low"))


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _age_hours(note: Notification, now: datetime) -> float:
    created = _aware(note.created_at)
    if created is None:
        return 0.0
    return max(0.0, (now - created).total_seconds() / 3600)


def priority_score(note: Notification,
                   now: datetime | None = None) -> dict:
    """Explainable priority: kind weight + urgency words + waiting time.

    Read notifications keep their score (for sorting history) but are
    flagged ``is_read`` so queues can drop them.  Waiting time adds at
    most 20 points, reached after roughly ten days unread.
    """
    moment = now or datetime.now(timezone.utc)
    text = f"{note.title} {note.body}".casefold()
    urgent_hits = sorted({word for word in _URGENT_WORDS if word in text})
    age = _age_hours(note, moment)
    waiting = 0.0 if note.read_at else min(20.0, age / 12.0)
    score = round(KIND_WEIGHTS.get(note.kind, 10)
                  + 8.0 * len(urgent_hits) + waiting, 2)
    band = next(label for floor, label in _PRIORITY_BANDS
                if score >= floor)
    return {
        "score": score,
        "band": band,
        "kind_weight": KIND_WEIGHTS.get(note.kind, 10),
        "urgent_words": urgent_hits,
        "age_hours": round(age, 2),
        "waiting_points": round(waiting, 2),
        "is_read": note.read_at is not None,
    }


def _all_own(db: Session, user: User,
             limit: int = 2000) -> list[Notification]:
    return db.scalars(select(Notification).where(
        Notification.user_id == user.id)
        .order_by(Notification.created_at.desc())
        .limit(max(1, min(limit, 5000)))).all()


def _enriched(note: Notification, now: datetime) -> dict:
    view = public(note)
    view["priority"] = priority_score(note, now=now)
    return view


def priority_queue(db: Session, user: User, limit: int = 50,
                   min_band: str = "") -> dict:
    """Unread notifications ordered by priority, highest first."""
    now = datetime.now(timezone.utc)
    floors = {label: floor for floor, label in _PRIORITY_BANDS}
    floor = floors.get(min_band, 0)
    rows = [note for note in _all_own(db, user) if note.read_at is None]
    views = [_enriched(note, now) for note in rows]
    views = [view for view in views if view["priority"]["score"] >= floor]
    views.sort(key=lambda view: (-view["priority"]["score"],
                                 view["created_at"]))
    bands = Counter(view["priority"]["band"] for view in views)
    return {
        "count": min(len(views), limit),
        "total_unread": len(rows),
        "by_band": {label: bands.get(label, 0)
                    for _, label in _PRIORITY_BANDS},
        "notifications": views[:max(1, min(limit, 200))],
    }


def search_notifications(db: Session, user: User, query_text: str,
                         limit: int = 50,
                         unread_only: bool = False) -> dict:
    """Ranked text search: title hits outrank body hits, then priority."""
    needle = (query_text or "").strip().casefold()
    if not needle:
        return {"query": query_text, "count": 0, "total": 0,
                "notifications": []}
    now = datetime.now(timezone.utc)
    terms = list(dict.fromkeys(needle.split()))
    views = []
    for note in _all_own(db, user):
        if unread_only and note.read_at is not None:
            continue
        title, body = note.title.casefold(), note.body.casefold()
        matched = [term for term in terms if term in title or term in body]
        if not matched:
            continue
        view = _enriched(note, now)
        view["matched_terms"] = matched
        view["matched_in"] = (
            (["title"] if any(term in title for term in terms) else [])
            + (["body"] if any(term in body for term in terms) else []))
        view["search_score"] = round(
            (5.0 if needle in title else 0.0)
            + 2.0 * sum(1 for term in terms if term in title)
            + 1.0 * sum(1 for term in terms if term in body)
            + view["priority"]["score"] / 100.0, 3)
        views.append(view)
    views.sort(key=lambda view: (-view["search_score"],
                                 view["created_at"]))
    return {"query": query_text,
            "count": min(len(views), limit), "total": len(views),
            "notifications": views[:max(1, min(limit, 200))]}


def filter_notifications(db: Session, user: User, *,
                         kinds: list[str] | None = None,
                         read_state: str = "all",
                         query_text: str = "",
                         min_priority: float = 0,
                         since_hours: int | None = None,
                         until_hours_ago: int | None = None,
                         sort: str = "priority",
                         limit: int = 50, offset: int = 0) -> dict:
    """Multi-condition filter (kinds, read state, text, priority, age)."""
    now = datetime.now(timezone.utc)
    wanted_kinds = {kind for kind in (kinds or []) if kind in KINDS}
    needle = (query_text or "").strip().casefold()
    views = []
    for note in _all_own(db, user):
        if wanted_kinds and note.kind not in wanted_kinds:
            continue
        if read_state == "unread" and note.read_at is not None:
            continue
        if read_state == "read" and note.read_at is None:
            continue
        if needle and needle not in f"{note.title} {note.body}".casefold():
            continue
        age = _age_hours(note, now)
        if since_hours is not None and age > since_hours:
            continue
        if until_hours_ago is not None and age < until_hours_ago:
            continue
        view = _enriched(note, now)
        if view["priority"]["score"] < min_priority:
            continue
        views.append(view)
    if sort == "oldest":
        views.sort(key=lambda view: view["created_at"])
    elif sort == "newest":
        views.sort(key=lambda view: view["created_at"], reverse=True)
    elif sort == "kind":
        views.sort(key=lambda view: (view["kind"], view["created_at"]))
    else:  # priority
        views.sort(key=lambda view: (-view["priority"]["score"],
                                     view["created_at"]))
    page = views[max(0, offset):max(0, offset) + max(1, min(limit, 200))]
    return {"count": len(page), "total": len(views),
            "limit": max(1, min(limit, 200)), "offset": max(0, offset),
            "notifications": page}


def group_notifications(db: Session, user: User,
                        unread_only: bool = False,
                        limit: int = 50) -> dict:
    """Group by (kind, normalized title): repeats collapse into one row."""
    now = datetime.now(timezone.utc)
    groups: dict[tuple[str, str], dict] = {}
    for note in _all_own(db, user):
        if unread_only and note.read_at is not None:
            continue
        key = (note.kind, " ".join(note.title.casefold().split()))
        group = groups.setdefault(key, {
            "kind": note.kind, "title": note.title, "count": 0,
            "unread": 0, "latest_at": None, "oldest_at": None,
            "ids": [], "max_priority": 0.0})
        group["count"] += 1
        group["unread"] += 1 if note.read_at is None else 0
        stamp = note.created_at.isoformat() if note.created_at else None
        if stamp and (group["latest_at"] is None
                      or stamp > group["latest_at"]):
            group["latest_at"] = stamp
        if stamp and (group["oldest_at"] is None
                      or stamp < group["oldest_at"]):
            group["oldest_at"] = stamp
        if len(group["ids"]) < 20:
            group["ids"].append(note.id)
        group["max_priority"] = max(
            group["max_priority"], priority_score(note, now=now)["score"])
    rows = sorted(groups.values(),
                  key=lambda group: (-group["unread"], -group["count"],
                                     group["title"]))
    return {"count": min(len(rows), limit), "total_groups": len(rows),
            "groups": rows[:max(1, min(limit, 200))]}


def duplicate_groups(db: Session, user: User,
                     min_count: int = 2) -> dict:
    """Groups repeated at least ``min_count`` times (cleanup candidates)."""
    grouped = group_notifications(db, user, limit=200)
    rows = [group for group in grouped["groups"]
            if group["count"] >= max(2, min_count)]
    return {"count": len(rows), "min_count": max(2, min_count),
            "groups": rows,
            "extra_copies": sum(group["count"] - 1 for group in rows)}


def timeline(db: Session, user: User, days: int = 14) -> dict:
    """Per-day arrivals/read counts for the last ``days`` days (UTC)."""
    window = max(1, min(days, 90))
    today = datetime.now(timezone.utc).date()
    buckets = {}
    for offset in range(window - 1, -1, -1):
        day = today - timedelta(days=offset)
        buckets[day] = {"date": day.isoformat(),
                        "weekday": day.strftime("%A"),
                        "created": 0, "read": 0, "unread": 0,
                        "by_kind": Counter()}
    for note in _all_own(db, user):
        created = _aware(note.created_at)
        if created is None or created.date() not in buckets:
            continue
        bucket = buckets[created.date()]
        bucket["created"] += 1
        bucket["by_kind"][note.kind] += 1
        if note.read_at is None:
            bucket["unread"] += 1
        read_at = _aware(note.read_at)
        if read_at is not None and read_at.date() in buckets:
            buckets[read_at.date()]["read"] += 1
    rows = []
    for bucket in buckets.values():
        bucket["by_kind"] = {kind: bucket["by_kind"].get(kind, 0)
                             for kind in sorted(KINDS)}
        rows.append(bucket)
    return {"days": window,
            "total_created": sum(row["created"] for row in rows),
            "total_read": sum(row["read"] for row in rows),
            "daily": rows}


def kind_trends(db: Session, user: User, days: int = 7) -> dict:
    """This window vs the previous one, per kind (direction included)."""
    window = max(1, min(days, 90))
    now = datetime.now(timezone.utc)
    current, previous = Counter(), Counter()
    for note in _all_own(db, user):
        age_days = _age_hours(note, now) / 24
        if age_days <= window:
            current[note.kind] += 1
        elif age_days <= 2 * window:
            previous[note.kind] += 1
    rows = []
    for kind in sorted(KINDS):
        now_count, before = current.get(kind, 0), previous.get(kind, 0)
        change = now_count - before
        rows.append({
            "kind": kind, "current": now_count, "previous": before,
            "change": change,
            "direction": ("up" if change > 0 else
                          "down" if change < 0 else "flat"),
            "change_percent": (round(100 * change / before, 1)
                               if before else None),
        })
    return {"window_days": window, "kinds": rows,
            "current_total": sum(current.values()),
            "previous_total": sum(previous.values())}


def read_latency(db: Session, user: User) -> dict:
    """How long notifications wait before being read (hours)."""
    waits = []
    by_kind: dict[str, list[float]] = {}
    for note in _all_own(db, user):
        created, read_at = _aware(note.created_at), _aware(note.read_at)
        if created is None or read_at is None:
            continue
        hours = max(0.0, (read_at - created).total_seconds() / 3600)
        waits.append(hours)
        by_kind.setdefault(note.kind, []).append(hours)

    def summarize(values: list[float]) -> dict:
        if not values:
            return {"count": 0, "average_hours": None,
                    "median_hours": None, "max_hours": None}
        ordered = sorted(values)
        middle = len(ordered) // 2
        median = (ordered[middle] if len(ordered) % 2
                  else (ordered[middle - 1] + ordered[middle]) / 2)
        return {"count": len(values),
                "average_hours": round(sum(values) / len(values), 2),
                "median_hours": round(median, 2),
                "max_hours": round(max(values), 2)}

    return {"overall": summarize(waits),
            "by_kind": {kind: summarize(by_kind.get(kind, []))
                        for kind in sorted(KINDS)}}


def stale_unread(db: Session, user: User, older_than_hours: int = 72,
                 limit: int = 50) -> dict:
    """Unread notifications waiting too long, most urgent first."""
    now = datetime.now(timezone.utc)
    views = []
    for note in _all_own(db, user):
        if note.read_at is not None:
            continue
        age = _age_hours(note, now)
        if age < max(1, older_than_hours):
            continue
        view = _enriched(note, now)
        view["waiting_hours"] = round(age, 2)
        views.append(view)
    views.sort(key=lambda view: (-view["priority"]["score"],
                                 -view["waiting_hours"]))
    return {"count": min(len(views), limit), "total": len(views),
            "older_than_hours": max(1, older_than_hours),
            "notifications": views[:max(1, min(limit, 200))]}


# --- Rules -----------------------------------------------------------------
# A rule is a dict: {name, kind?, contains?, min_priority?, action}
# where action is "mark_read", "delete" or "keep" (report only).
# Evaluation is pure; applying is a separate explicit step.

RULE_ACTIONS = {"mark_read", "delete", "keep"}


def validate_rule(rule: dict) -> dict:
    """Normalize one caller-supplied rule or raise ``ValueError``."""
    if not isinstance(rule, dict):
        raise ValueError("each rule must be an object")
    action = str(rule.get("action") or "keep").strip().lower()
    if action not in RULE_ACTIONS:
        raise ValueError(
            f"action must be one of {', '.join(sorted(RULE_ACTIONS))}")
    kind = rule.get("kind")
    if kind is not None and kind not in KINDS:
        raise ValueError(
            f"kind must be one of {', '.join(sorted(KINDS))}")
    contains = str(rule.get("contains") or "").strip()
    if len(contains) > 120:
        raise ValueError("contains must be at most 120 characters")
    try:
        min_priority = float(rule.get("min_priority") or 0)
    except (TypeError, ValueError) as exc:
        raise ValueError("min_priority must be a number") from exc
    if not 0 <= min_priority <= 200:
        raise ValueError("min_priority must be between 0 and 200")
    if kind is None and not contains and not min_priority:
        raise ValueError(
            "a rule needs at least one of kind, contains, min_priority")
    return {
        "name": str(rule.get("name") or "rule")[:80],
        "kind": kind,
        "contains": contains,
        "min_priority": min_priority,
        "action": action,
        "unread_only": bool(rule.get("unread_only", True)),
    }


def rule_matches(rule: dict, note: Notification,
                 now: datetime | None = None) -> bool:
    """True when every condition present in ``rule`` holds for ``note``."""
    if rule.get("unread_only", True) and note.read_at is not None:
        return False
    if rule.get("kind") and note.kind != rule["kind"]:
        return False
    contains = (rule.get("contains") or "").casefold()
    if contains and contains not in f"{note.title} {note.body}".casefold():
        return False
    if rule.get("min_priority"):
        if priority_score(note, now=now)["score"] < rule["min_priority"]:
            return False
    return True


def evaluate_rules(db: Session, user: User, rules: list[dict]) -> dict:
    """Dry-run: which own notifications each rule would touch."""
    cleaned = [validate_rule(rule) for rule in rules or []]
    now = datetime.now(timezone.utc)
    notes = _all_own(db, user)
    report = []
    for rule in cleaned:
        matched = [note for note in notes if rule_matches(rule, note, now)]
        report.append({
            "rule": rule,
            "matched": len(matched),
            "matched_ids": [note.id for note in matched[:50]],
            "sample_titles": [note.title for note in matched[:5]],
        })
    return {"dry_run": True, "rules": report,
            "total_matched": sum(item["matched"] for item in report)}


def apply_rules(db: Session, user: User, rules: list[dict]) -> dict:
    """Apply rules in order; first matching rule wins per notification."""
    cleaned = [validate_rule(rule) for rule in rules or []]
    now = datetime.now(timezone.utc)
    notes = _all_own(db, user)
    outcomes = []
    for rule in cleaned:
        outcomes.append({"rule": rule, "matched": 0, "marked_read": 0,
                         "deleted": 0, "kept": 0})
    handled: set[str] = set()
    for note in notes:
        if note.id in handled:
            continue
        for index, rule in enumerate(cleaned):
            if not rule_matches(rule, note, now):
                continue
            handled.add(note.id)
            outcomes[index]["matched"] += 1
            if rule["action"] == "mark_read" and note.read_at is None:
                note.read_at = now
                outcomes[index]["marked_read"] += 1
            elif rule["action"] == "delete":
                db.delete(note)
                outcomes[index]["deleted"] += 1
            else:
                outcomes[index]["kept"] += 1
            break
    db.commit()
    return {"dry_run": False, "rules": outcomes,
            "total_matched": sum(item["matched"] for item in outcomes)}


def mark_filtered_read(db: Session, user: User, *,
                       kinds: list[str] | None = None,
                       query_text: str = "",
                       older_than_hours: int | None = None) -> dict:
    """Mark read every unread own notification matching the filter."""
    now = datetime.now(timezone.utc)
    wanted = {kind for kind in (kinds or []) if kind in KINDS}
    needle = (query_text or "").strip().casefold()
    changed = 0
    for note in _all_own(db, user):
        if note.read_at is not None:
            continue
        if wanted and note.kind not in wanted:
            continue
        if needle and needle not in f"{note.title} {note.body}".casefold():
            continue
        if (older_than_hours is not None
                and _age_hours(note, now) < older_than_hours):
            continue
        note.read_at = now
        changed += 1
    db.commit()
    return {"marked_read": changed}


def delete_filtered(db: Session, user: User, *,
                    kinds: list[str] | None = None,
                    read_only: bool = True,
                    query_text: str = "") -> dict:
    """Delete own notifications matching the filter (read ones by
    default, mirroring purge so unread alerts survive unless asked)."""
    wanted = {kind for kind in (kinds or []) if kind in KINDS}
    needle = (query_text or "").strip().casefold()
    deleted = 0
    for note in _all_own(db, user):
        if read_only and note.read_at is None:
            continue
        if wanted and note.kind not in wanted:
            continue
        if needle and needle not in f"{note.title} {note.body}".casefold():
            continue
        db.delete(note)
        deleted += 1
    db.commit()
    return {"deleted": deleted, "read_only": read_only}


