from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Annotated

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from nova_api.db import get_db
from nova_api.models import RevokedAccessToken, User, UserSession
from nova_api.services.auth import (
    access_token_fingerprint,
    assess_session_risk,
    read_access_token_claims,
)

bearer = HTTPBearer(auto_error=False)

def current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    db: Session = Depends(get_db),
) -> User:
    if credentials is None or credentials.scheme.casefold() != "bearer":
        raise HTTPException(status_code=401, detail="Sign in to access this resource.")
    raw_token = credentials.credentials
    claims = read_access_token_claims(raw_token)
    user_id = str(claims["sub"])
    revoked = db.scalar(select(RevokedAccessToken.id).where(
        RevokedAccessToken.token_hash == access_token_fingerprint(raw_token)
    ))
    if revoked is not None:
        raise HTTPException(status_code=401, detail="This access token has been revoked. Sign in again.")
    user = db.get(User, user_id)
    if user is None or not user.is_active:
        raise HTTPException(status_code=401, detail="Account is unavailable.")
    if int(claims.get("ver", 0)) != int(user.token_version or 0):
        raise HTTPException(status_code=401, detail="This session has been signed out. Sign in again.")
    jti = claims.get("jti")
    if jti:
        session = db.scalar(select(UserSession).where(
            UserSession.jti == str(jti), UserSession.user_id == user.id
        ))
        if session is not None:
            now = datetime.now(timezone.utc)
            expires = session.expires_at
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=timezone.utc)
            if session.revoked_at is not None or expires <= now:
                raise HTTPException(status_code=401, detail="This session has been revoked. Sign in again.")
            last_seen = session.last_seen_at
            if last_seen.tzinfo is None:
                last_seen = last_seen.replace(tzinfo=timezone.utc)
            if now - last_seen > timedelta(minutes=5):
                session.last_seen_at = now
                db.commit()
    return user


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def session_is_usable(session: UserSession | None,
                      now: datetime | None = None) -> bool:
    """A stored session is usable only while unrevoked and unexpired."""
    if session is None:
        return False
    moment = _utc(now or datetime.now(timezone.utc))
    return session.revoked_at is None and _utc(session.expires_at) > moment


def current_session(
    user: User = Depends(current_user),
    credentials: Annotated[HTTPAuthorizationCredentials | None,
                           Depends(bearer)] = None,
    db: Session = Depends(get_db),
) -> UserSession | None:
    """The stored device session behind this request, if one exists.

    Older tokens without a session row return None instead of failing;
    `current_user` has already enforced revocation for known sessions.
    """
    if credentials is None:
        return None
    claims = read_access_token_claims(credentials.credentials)
    jti = claims.get("jti")
    if not jti:
        return None
    return db.scalar(select(UserSession).where(
        UserSession.jti == str(jti), UserSession.user_id == user.id
    ))


def require_verified_email(user: User = Depends(current_user)) -> User:
    """Dependency for actions that should need a verified account email."""
    if not user.email_verified:
        raise HTTPException(
            status_code=403,
            detail="Verify your email before using this feature.",
        )
    return user


def session_risk(session: UserSession, *, user: User,
                 is_current: bool = False,
                 current_ip_hash: str | None = None,
                 known_device: bool | None = None,
                 now: datetime | None = None) -> dict:
    """Risk view of one session, scoped to its owner (no raw IP/UA)."""
    same_network = None
    if current_ip_hash and session.ip_hash:
        same_network = session.ip_hash == current_ip_hash
    return assess_session_risk(
        created_at=session.created_at,
        expires_at=session.expires_at,
        last_seen_at=session.last_seen_at,
        revoked_at=session.revoked_at,
        is_current=is_current,
        same_network_as_current=same_network,
        known_device=known_device,
        email_verified=bool(user.email_verified),
        now=now,
    )


# ---------------------------------------------------------------------------
# Richer auth context for routes that need more than the user row: which
# device session made the call, when the token expires, and whether the
# account is verified.  The raw token never leaves this layer; only a
# short fingerprint prefix is exposed for support/diagnostics.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AuthContext:
    user: User
    session: UserSession | None
    token_fingerprint_prefix: str
    token_expires_at: datetime | None
    token_version: int

    @property
    def user_id(self) -> str:
        return str(self.user.id)

    @property
    def email_verified(self) -> bool:
        return bool(self.user.email_verified)

    @property
    def has_device_session(self) -> bool:
        return self.session is not None

    def public(self) -> dict:
        """Metadata-only view, safe to return to the account owner."""
        return {
            "user_id": self.user_id,
            "email_verified": self.email_verified,
            "has_device_session": self.has_device_session,
            "device": (self.session.device_label
                       if self.session is not None else None),
            "token_fingerprint_prefix": self.token_fingerprint_prefix,
            "token_expires_at": (
                self.token_expires_at.isoformat()
                if self.token_expires_at is not None else None),
            "token_version": self.token_version,
        }


def _claims_or_none(
        credentials: HTTPAuthorizationCredentials | None) -> dict | None:
    if credentials is None or credentials.scheme.casefold() != "bearer":
        return None
    try:
        return read_access_token_claims(credentials.credentials)
    except HTTPException:
        return None


def auth_context(
    user: User = Depends(current_user),
    credentials: Annotated[HTTPAuthorizationCredentials | None,
                           Depends(bearer)] = None,
    db: Session = Depends(get_db),
) -> AuthContext:
    """The authenticated user plus their device session and token timing."""
    claims = _claims_or_none(credentials) or {}
    session = None
    jti = claims.get("jti")
    if jti:
        session = db.scalar(select(UserSession).where(
            UserSession.jti == str(jti), UserSession.user_id == user.id))
    expires_at = None
    if isinstance(claims.get("exp"), int):
        expires_at = datetime.fromtimestamp(claims["exp"], tz=timezone.utc)
    fingerprint = ""
    if credentials is not None:
        fingerprint = access_token_fingerprint(credentials.credentials)[:12]
    return AuthContext(
        user=user, session=session,
        token_fingerprint_prefix=fingerprint,
        token_expires_at=expires_at,
        token_version=int(claims.get("ver", 0) or 0),
    )


def optional_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None,
                           Depends(bearer)] = None,
    db: Session = Depends(get_db),
) -> User | None:
    """The signed-in user, or None for anonymous/invalid credentials.

    For endpoints that personalise when possible but must not fail for
    signed-out callers.  A revoked or stale token is anonymous here, not
    an error, and never resolves to a different account.
    """
    if credentials is None:
        return None
    try:
        return current_user(credentials, db)
    except HTTPException:
        return None


def require_active_user(user: User = Depends(current_user)) -> User:
    """Explicit active-account guard for sensitive owner actions."""
    if not user.is_active:
        raise HTTPException(status_code=403,
                            detail="This account is disabled.")
    return user


def require_verified_context(
        context: AuthContext = Depends(auth_context)) -> AuthContext:
    """Auth context that additionally demands a verified email."""
    if not context.email_verified:
        raise HTTPException(
            status_code=403,
            detail="Verify your email before using this feature.")
    return context


def own_session_or_404(db: Session, user: User,
                       session_id: str) -> UserSession:
    """One of the caller's own sessions; foreign ids look nonexistent."""
    session = db.scalar(select(UserSession).where(
        UserSession.id == str(session_id),
        UserSession.user_id == user.id))
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found.")
    return session


def session_counts(db: Session, user: User,
                   now: datetime | None = None) -> dict:
    """Total/active/revoked/expired session counts for the owner only."""
    moment = _utc(now or datetime.now(timezone.utc))
    rows = db.scalars(select(UserSession).where(
        UserSession.user_id == user.id)).all()
    active = [row for row in rows if session_is_usable(row, moment)]
    revoked = [row for row in rows if row.revoked_at is not None]
    expired = [row for row in rows
               if row.revoked_at is None and not session_is_usable(row, moment)]
    return {
        "total": len(rows),
        "active": len(active),
        "revoked": len(revoked),
        "expired": len(expired),
        "devices": len({row.device_label for row in active}),
        "newest_active_at": (
            max(_utc(row.created_at) for row in active).isoformat()
            if active else None),
    }


def stale_sessions(db: Session, user: User, *, idle_days: int = 30,
                   keep_session_id: str | None = None,
                   now: datetime | None = None) -> list[UserSession]:
    """Own unrevoked sessions idle at least ``idle_days`` (never current)."""
    days = max(1, min(365, int(idle_days)))
    moment = _utc(now or datetime.now(timezone.utc))
    cutoff = moment - timedelta(days=days)
    rows = db.scalars(select(UserSession).where(
        UserSession.user_id == user.id,
        UserSession.revoked_at.is_(None))).all()
    return [row for row in rows
            if str(row.id) != str(keep_session_id)
            and _utc(row.last_seen_at) <= cutoff]


def revoke_stale_sessions(db: Session, user: User, *, idle_days: int = 30,
                          keep_session_id: str | None = None,
                          now: datetime | None = None) -> int:
    """Revoke the caller's idle sessions; returns how many were closed.

    The session making the request is preserved by id, and other users'
    sessions are unreachable because every query is owner-scoped.
    """
    moment = _utc(now or datetime.now(timezone.utc))
    rows = stale_sessions(db, user, idle_days=idle_days,
                          keep_session_id=keep_session_id, now=moment)
    for row in rows:
        row.revoked_at = moment
    if rows:
        db.commit()
    return len(rows)


def active_session_total(db: Session, user: User) -> int:
    """Cheap SQL count of unrevoked, unexpired sessions for the owner."""
    now = datetime.now(timezone.utc)
    return db.scalar(select(func.count(UserSession.id)).where(
        UserSession.user_id == user.id,
        UserSession.revoked_at.is_(None),
        UserSession.expires_at > now)) or 0
