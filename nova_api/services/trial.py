"""Trial system: a 10-minute session, then it locks.

A trial is a per-user countdown with usage limits.  When time runs
out the trial locks automatically (lazily, on the next check, and
the lock is recorded + notified).  Activation is either a one-time
code (stored hashed, shown once) or a verified account state.
All data handled here is training-lab in tests; audit events carry
statuses and counters only, never activation codes.
"""
import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from nova_api.config import settings
from nova_api.models import AuditEvent, TrialActivation, TrialSession, User
from nova_api.services.notifications import notify

DEFAULT_SECONDS = 10 * 60
MIN_SECONDS = 1
MAX_SECONDS = 60 * 60
WARN_AT_SECONDS = (120, 30)


class TrialError(ValueError):
    """Invalid trial request (bad duration, locked, code reuse...)."""


def _now(now: datetime | None) -> datetime:
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _audit(db: Session, user: User, event: str, **details) -> None:
    db.add(AuditEvent(user_id=user.id, event_type=event, details=details))


def _latest(db: Session, user: User) -> TrialSession | None:
    return db.scalar(select(TrialSession).where(
        TrialSession.user_id == user.id,
    ).order_by(TrialSession.created_at.desc()))


def _refresh(db: Session, user: User, trial: TrialSession,
             now: datetime) -> TrialSession:
    """Apply countdown transitions: warnings, then automatic lock."""
    if trial.status != "active":
        return trial
    remaining = (_aware(trial.expires_at) - now).total_seconds()
    if remaining <= 0:
        trial.status = "locked"
        trial.locked_at = now
        _audit(db, user, "trial.locked", trial_id=trial.id,
               actions_used=trial.actions_used)
        if not trial.notified_locked:
            trial.notified_locked = True
            notify(db, user.id, "انتهت التجربة واتقفلت",
                   "خلصت مدة التجربة. فعّل حسابك عشان تكمل.",
                   kind="system")
        db.commit()
        return trial
    for threshold in WARN_AT_SECONDS:
        flag = "notified_warn_120" if threshold == 120 else "notified_warn_30"
        if remaining <= threshold and not getattr(trial, flag):
            setattr(trial, flag, True)
            notify(db, user.id, "التجربة قربت تخلص",
                   f"فاضل حوالي {int(remaining)} ثانية على قفل التجربة.",
                   kind="system")
            _audit(db, user, "trial.expiring_soon", trial_id=trial.id,
                   remaining_seconds=int(remaining))
            db.commit()
    return trial


def public(trial: TrialSession | None, now: datetime | None = None) -> dict:
    if trial is None:
        return {"status": "none", "is_locked": False, "is_active": False,
                "remaining_seconds": 0, "countdown": "00:00",
                "summary_ar": "مفيش تجربة بدأت لسه."}
    moment = _now(now)
    remaining = 0
    if trial.status == "active":
        remaining = max(0, int(
            (_aware(trial.expires_at) - moment).total_seconds()))
    minutes, seconds = divmod(remaining, 60)
    summaries = {
        "active": f"التجربة شغالة، فاضل {minutes:02d}:{seconds:02d}.",
        "locked": "التجربة خلصت واتقفلت. فعّل عشان تكمل.",
        "activated": "الحساب مفعّل، مفيش قفل تجربة.",
    }
    return {
        "id": trial.id,
        "status": trial.status,
        "is_active": trial.status == "active",
        "is_locked": trial.status == "locked",
        "is_activated": trial.status == "activated",
        "duration_seconds": trial.duration_seconds,
        "remaining_seconds": remaining,
        "countdown": f"{minutes:02d}:{seconds:02d}",
        "actions_used": trial.actions_used,
        "actions_limit": trial.actions_limit,
        "actions_left": max(0, trial.actions_limit - trial.actions_used),
        "started_at": _aware(trial.started_at).isoformat(),
        "expires_at": _aware(trial.expires_at).isoformat(),
        "locked_at": (_aware(trial.locked_at).isoformat()
                      if trial.locked_at else None),
        "activated_at": (_aware(trial.activated_at).isoformat()
                         if trial.activated_at else None),
        "activation_method": trial.activation_method or None,
        "summary_ar": summaries.get(trial.status, trial.status),
    }


def status(db: Session, user: User,
           now: datetime | None = None) -> dict:
    moment = _now(now)
    trial = _latest(db, user)
    if trial is not None:
        trial = _refresh(db, user, trial, moment)
    return public(trial, moment)


def start(db: Session, user: User, duration_seconds: int | None = None,
          now: datetime | None = None) -> dict:
    moment = _now(now)
    duration = duration_seconds or settings.trial_seconds
    if not MIN_SECONDS <= duration <= MAX_SECONDS:
        raise TrialError(
            f"duration_seconds must be {MIN_SECONDS}..{MAX_SECONDS}")
    current = _latest(db, user)
    if current is not None:
        current = _refresh(db, user, current, moment)
        if current.status == "active":
            raise TrialError("a trial is already running")
        if current.status == "activated":
            raise TrialError("account is already activated")
    used = db.scalar(select(func.count()).select_from(TrialSession).where(
        TrialSession.user_id == user.id)) or 0
    if used >= settings.trial_max_sessions:
        raise TrialError("trial limit reached; activation is required")
    trial = TrialSession(
        user_id=user.id, status="active", duration_seconds=duration,
        actions_limit=settings.trial_max_actions, actions_used=0,
        started_at=moment, expires_at=moment + timedelta(seconds=duration))
    db.add(trial)
    db.flush()
    _audit(db, user, "trial.started", trial_id=trial.id,
           duration_seconds=duration)
    notify(db, user.id, "بدأت التجربة",
           f"عندك {duration // 60} دقايق تجربة قبل القفل.",
           kind="system")
    db.commit()
    db.refresh(trial)
    return public(trial, moment)


def use_action(db: Session, user: User, action: str = "use",
               now: datetime | None = None) -> dict:
    """Spend one trial action; locked/over-limit trials are refused."""
    moment = _now(now)
    trial = _latest(db, user)
    if trial is None:
        raise TrialError("no trial has started")
    trial = _refresh(db, user, trial, moment)
    if trial.status == "locked":
        raise TrialError("trial is locked; activation is required")
    if trial.status == "activated":
        return {**public(trial, moment), "action": action[:40],
                "allowed": True}
    if trial.actions_used >= trial.actions_limit:
        raise TrialError("trial action limit reached")
    trial.actions_used += 1
    _audit(db, user, "trial.action", trial_id=trial.id,
           action=action[:40], actions_used=trial.actions_used)
    db.commit()
    return {**public(trial, moment), "action": action[:40],
            "allowed": True}


def check_access(db: Session, user: User,
                 now: datetime | None = None) -> dict:
    """Gate other systems can call: allowed only while active/activated."""
    moment = _now(now)
    trial = _latest(db, user)
    if trial is None:
        return {"allowed": False, "reason": "no_trial",
                **public(None, moment)}
    trial = _refresh(db, user, trial, moment)
    allowed = trial.status in {"active", "activated"}
    return {"allowed": allowed,
            "reason": "ok" if allowed else "locked",
            **public(trial, moment)}


def _code_hash(code: str) -> str:
    return hashlib.sha256(code.strip().upper().encode()).hexdigest()


def issue_activation_code(db: Session, user: User,
                          now: datetime | None = None) -> dict:
    """Create a one-time activation code; shown once, stored hashed."""
    moment = _now(now)
    code = "NOVA-" + "-".join(
        secrets.token_hex(2).upper() for _ in range(3))
    row = TrialActivation(
        user_id=user.id, code_hash=_code_hash(code), status="issued",
        expires_at=moment + timedelta(days=7))
    db.add(row)
    db.flush()
    _audit(db, user, "trial.activation_code_issued",
           activation_id=row.id)
    db.commit()
    return {"activation_id": row.id, "code": code,
            "expires_at": _aware(row.expires_at).isoformat(),
            "summary_ar": "ده رمز التفعيل، بيظهر مرة واحدة بس."}


def _activate(db: Session, user: User, method: str,
              moment: datetime) -> dict:
    trial = _latest(db, user)
    if trial is not None and trial.status == "activated":
        raise TrialError("account is already activated")
    if trial is None:
        trial = TrialSession(
            user_id=user.id, status="activated",
            duration_seconds=settings.trial_seconds,
            actions_limit=settings.trial_max_actions, actions_used=0,
            started_at=moment, expires_at=moment)
        db.add(trial)
        db.flush()
    trial.status = "activated"
    trial.activated_at = moment
    trial.activation_method = method
    _audit(db, user, "trial.activated", trial_id=trial.id, method=method)
    notify(db, user.id, "اتفعّل الحساب",
           "مفيش قفل تجربة بعد كده.", kind="system")
    db.commit()
    db.refresh(trial)
    return public(trial, moment)


def activate_with_code(db: Session, user: User, code: str,
                       now: datetime | None = None) -> dict:
    moment = _now(now)
    row = db.scalar(select(TrialActivation).where(
        TrialActivation.user_id == user.id,
        TrialActivation.code_hash == _code_hash(code),
    ).order_by(TrialActivation.created_at.desc()))
    if row is None or row.status != "issued":
        raise TrialError("activation code is invalid or already used")
    if _aware(row.expires_at) <= moment:
        row.status = "expired"
        db.commit()
        raise TrialError("activation code has expired")
    result = _activate(db, user, "code", moment)
    row.status = "used"
    row.used_at = moment
    db.commit()
    return result


def activate_verified_account(db: Session, user: User,
                              now: datetime | None = None) -> dict:
    """Activation by account state: a verified email unlocks fully."""
    if not user.email_verified:
        raise TrialError("email is not verified yet")
    return _activate(db, user, "verified_account", _now(now))


def history(db: Session, user: User, limit: int = 20,
            now: datetime | None = None) -> dict:
    moment = _now(now)
    rows = db.scalars(select(TrialSession).where(
        TrialSession.user_id == user.id,
    ).order_by(TrialSession.created_at.desc()).limit(
        max(1, min(limit, 100)))).all()
    return {"trials": [public(row, moment) for row in rows],
            "count": len(rows)}
