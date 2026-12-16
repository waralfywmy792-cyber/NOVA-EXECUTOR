from datetime import datetime, timedelta, timezone
from typing import Annotated

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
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
