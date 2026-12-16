"""Account registration, throttled login, and server-side session revocation."""
import hashlib
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from nova_api.config import settings
from nova_api.db import get_db
from nova_api.models import AuditEvent, LoginAttempt, RevokedAccessToken, User
from nova_api.schemas.auth import AuthResponse, LoginRequest, RegisterRequest
from nova_api.services.auth import (
    access_token_expiry,
    access_token_fingerprint,
    create_access_token,
    hash_password,
    verify_password,
)
from nova_api.services.dependencies import bearer, current_user

router = APIRouter()


def _response(user: User, token: str) -> AuthResponse:
    return AuthResponse(
        access_token=token,
        expires_in=settings.auth_token_minutes * 60,
        user_id=user.id,
        email=user.email,
    )


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _client_ip(request: Request) -> str:
    # Only the direct peer is trusted here; a deployment behind a proxy must
    # configure trusted proxy handling at the server layer, not trust headers.
    return request.client.host if request.client else "unknown"


def _check_login_throttle(db: Session, email: str, ip: str) -> None:
    """Database-backed throttle shared by every worker process."""
    now = datetime.now(timezone.utc)
    window_start = now - timedelta(minutes=settings.login_window_minutes)
    email_hash, ip_hash = _hash(email), _hash(ip)
    failures = db.scalar(
        select(func.count(LoginAttempt.id)).where(
            LoginAttempt.email_hash == email_hash,
            LoginAttempt.ip_hash == ip_hash,
            LoginAttempt.succeeded.is_(False),
            LoginAttempt.created_at >= window_start,
        )
    ) or 0
    ip_failures = db.scalar(
        select(func.count(LoginAttempt.id)).where(
            LoginAttempt.ip_hash == ip_hash,
            LoginAttempt.succeeded.is_(False),
            LoginAttempt.created_at >= window_start,
        )
    ) or 0
    if failures >= settings.login_max_failures or ip_failures >= settings.login_max_failures * 4:
        raise HTTPException(
            status_code=429,
            detail="Too many failed sign-in attempts. Try again later.",
            headers={"Retry-After": str(settings.login_lockout_minutes * 60)},
        )


@router.post("/auth/register", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
def register(payload: RegisterRequest, db: Session = Depends(get_db)):
    email = str(payload.email).strip().lower()
    if db.scalar(select(User).where(User.email == email)):
        raise HTTPException(status_code=409, detail="An account with this email already exists.")
    user = User(email=email, password_hash=hash_password(payload.password))
    db.add(user)
    db.flush()
    token = create_access_token(user.id, user.token_version or 0)
    db.add(AuditEvent(user_id=user.id, event_type="account.registered", details={}))
    db.commit()
    db.refresh(user)
    return _response(user, token)


@router.post("/auth/login", response_model=AuthResponse)
def login(payload: LoginRequest, request: Request, db: Session = Depends(get_db)):
    email = str(payload.email).strip().lower()
    ip = _client_ip(request)
    _check_login_throttle(db, email, ip)
    user = db.scalar(select(User).where(User.email == email))
    if not user or not user.is_active or not verify_password(payload.password, user.password_hash):
        db.add(LoginAttempt(email_hash=_hash(email), ip_hash=_hash(ip), succeeded=False))
        db.add(AuditEvent(
            user_id=user.id if user else None,
            event_type="account.login_failed",
            details={},
        ))
        db.commit()
        raise HTTPException(status_code=401, detail="Email or password is incorrect.")
    db.add(LoginAttempt(email_hash=_hash(email), ip_hash=_hash(ip), succeeded=True))
    # A successful sign-in clears this account's recent failures from this IP.
    db.execute(delete(LoginAttempt).where(
        LoginAttempt.email_hash == _hash(email),
        LoginAttempt.ip_hash == _hash(ip),
        LoginAttempt.succeeded.is_(False),
    ))
    token = create_access_token(user.id, user.token_version or 0)
    db.add(AuditEvent(user_id=user.id, event_type="account.login", details={}))
    db.execute(delete(RevokedAccessToken).where(
        RevokedAccessToken.expires_at <= datetime.now(timezone.utc)
    ))
    db.execute(delete(LoginAttempt).where(
        LoginAttempt.created_at
        <= datetime.now(timezone.utc) - timedelta(days=1)
    ))
    db.commit()
    return _response(user, token)


@router.post("/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(
    user: User = Depends(current_user),
    credentials: HTTPAuthorizationCredentials = Depends(bearer),
    db: Session = Depends(get_db),
):
    token = credentials.credentials
    fingerprint = access_token_fingerprint(token)
    already_revoked = db.scalar(
        select(RevokedAccessToken.id).where(
            RevokedAccessToken.token_hash == fingerprint
        )
    )
    if already_revoked is None:
        db.add(RevokedAccessToken(
            token_hash=fingerprint,
            user_id=user.id,
            expires_at=access_token_expiry(token),
        ))
        db.add(AuditEvent(user_id=user.id, event_type="account.logout", details={}))
        db.commit()


@router.post("/auth/logout-all", status_code=status.HTTP_204_NO_CONTENT)
def logout_all(
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Invalidate every outstanding token for this account, on every device."""
    user.token_version = int(user.token_version or 0) + 1
    db.add(AuditEvent(user_id=user.id, event_type="account.logout_all", details={}))
    db.commit()
