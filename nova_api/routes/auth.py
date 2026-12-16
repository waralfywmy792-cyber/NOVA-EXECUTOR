"""Account registration, throttled login, and server-side session revocation."""
import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from nova_api.config import settings
from nova_api.db import get_db
from nova_api.models import (
    AccountToken,
    AuditEvent,
    LoginAttempt,
    RevokedAccessToken,
    User,
    UserSession,
)
from nova_api.schemas.auth import (
    AuthResponse,
    LoginRequest,
    PasswordCheckRequest,
    PasswordCheckResponse,
    PasswordPolicyResponse,
    RegisterRequest,
)
from nova_api.services.auth import (
    access_token_expiry,
    access_token_fingerprint,
    create_access_token_with_jti,
    enforce_password_policy,
    evaluate_password,
    hash_password,
    parse_user_agent,
    password_policy,
    read_access_token_claims,
    verify_password,
)
from nova_api.services.dependencies import bearer, current_user, session_risk
from nova_api.services.email import (
    EmailDeliveryError,
    EmailNotConfigured,
    deliver_account_token,
    email_configured,
    mask_email,
)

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


def _device_label(request: Request) -> str:
    return parse_user_agent(request.headers.get("user-agent"))["label"]

def _issue_token(db: Session, user: User, request: Request) -> str:
    token, jti, iat, exp = create_access_token_with_jti(user.id, user.token_version or 0)
    db.add(UserSession(
        user_id=user.id,
        jti=jti,
        device_label=_device_label(request),
        ip_hash=_hash(_client_ip(request)),
        created_at=datetime.fromtimestamp(iat, tz=timezone.utc),
        expires_at=datetime.fromtimestamp(exp, tz=timezone.utc),
        last_seen_at=datetime.fromtimestamp(iat, tz=timezone.utc),
    ))
    return token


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
def register(payload: RegisterRequest, request: Request, db: Session = Depends(get_db)):
    email = str(payload.email).strip().lower()
    enforce_password_policy(payload.password, email)
    if db.scalar(select(User).where(User.email == email)):
        raise HTTPException(status_code=409, detail="An account with this email already exists.")
    user = User(email=email, password_hash=hash_password(payload.password))
    db.add(user)
    db.flush()
    token = _issue_token(db, user, request)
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
    token = _issue_token(db, user, request)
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
    claims = read_access_token_claims(token)
    session = db.scalar(select(UserSession).where(
        UserSession.jti == str(claims.get("jti", "")), UserSession.user_id == user.id
    ))
    if session is not None and session.revoked_at is None:
        session.revoked_at = datetime.now(timezone.utc)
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
    now = datetime.now(timezone.utc)
    for session in db.scalars(select(UserSession).where(
        UserSession.user_id == user.id, UserSession.revoked_at.is_(None)
    )).all():
        session.revoked_at = now
    db.add(AuditEvent(user_id=user.id, event_type="account.logout_all", details={}))
    db.commit()


# --- Sessions / devices -------------------------------------------------

@router.get("/auth/password-policy", response_model=PasswordPolicyResponse)
def get_password_policy():
    """Public rules so clients can guide users before they submit."""
    return password_policy()


@router.post("/auth/password-policy/check",
             response_model=PasswordCheckResponse)
def check_password(payload: PasswordCheckRequest):
    """Score a candidate password. Nothing is stored, logged, or echoed."""
    email = str(payload.email).lower() if payload.email else None
    return evaluate_password(payload.password, email)


def _session_rows(db: Session, user: User):
    return db.scalars(
        select(UserSession)
        .where(UserSession.user_id == user.id)
        .order_by(UserSession.created_at.desc())
        .limit(50)
    ).all()


def _known_devices(rows) -> set:
    """Device labels seen in more than one session on this account."""
    counts: dict[str, int] = {}
    for row in rows:
        counts[row.device_label] = counts.get(row.device_label, 0) + 1
    return {label for label, count in counts.items() if count > 1}


@router.get("/auth/sessions")
def list_sessions(
    request: Request,
    user: User = Depends(current_user),
    credentials: HTTPAuthorizationCredentials = Depends(bearer),
    db: Session = Depends(get_db),
):
    current_jti = str(read_access_token_claims(credentials.credentials).get("jti", ""))
    now = datetime.now(timezone.utc)
    rows = _session_rows(db, user)
    known = _known_devices(rows)
    current_ip_hash = _hash(_client_ip(request))
    sessions = []
    for row in rows:
        expires = row.expires_at
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        is_current = row.jti == current_jti
        sessions.append({
            "id": row.id,
            "device": row.device_label,
            "created_at": row.created_at.isoformat(),
            "expires_at": expires.isoformat(),
            "last_seen_at": row.last_seen_at.isoformat(),
            "revoked": row.revoked_at is not None,
            "active": row.revoked_at is None and expires > now,
            "current": is_current,
            "risk": session_risk(
                row, user=user, is_current=is_current,
                current_ip_hash=current_ip_hash,
                known_device=(row.device_label in known) or is_current,
                now=now,
            ),
        })
    active = [item for item in sessions if item["active"]]
    return {
        "sessions": sessions,
        "email_verified": bool(user.email_verified),
        "summary": {
            "total": len(sessions),
            "active": len(active),
            "devices": len({item["device"] for item in active}),
            "high_risk": sum(1 for item in active
                             if item["risk"]["level"] == "high"),
            "medium_risk": sum(1 for item in active
                               if item["risk"]["level"] == "medium"),
        },
    }


@router.get("/auth/security-summary")
def security_summary(
    request: Request,
    user: User = Depends(current_user),
    credentials: HTTPAuthorizationCredentials = Depends(bearer),
    db: Session = Depends(get_db),
):
    """Owner-only account security posture with actionable next steps."""
    now = datetime.now(timezone.utc)
    rows = _session_rows(db, user)
    known = _known_devices(rows)
    current_jti = str(read_access_token_claims(
        credentials.credentials).get("jti", ""))
    risks = [
        session_risk(row, user=user, is_current=row.jti == current_jti,
                     current_ip_hash=_hash(_client_ip(request)),
                     known_device=(row.device_label in known)
                     or row.jti == current_jti, now=now)
        for row in rows
    ]
    active_risks = [risk for risk in risks if risk["active"]]
    recommendations = []
    if not user.email_verified:
        recommendations.append({
            "code": "verify_email",
            "message_en": "Verify your email so password recovery can "
                          "reach you.",
            "message_ar": "أكّد بريدك عشان استرجاع كلمة السر يوصلك.",
        })
    if any(risk["level"] == "high" for risk in active_risks):
        recommendations.append({
            "code": "review_high_risk_sessions",
            "message_en": "Review high-risk sessions and revoke any "
                          "device you do not recognise.",
            "message_ar": "راجع الجلسات عالية المخاطر والغي أي جهاز "
                          "متعرفوش.",
        })
    if len(active_risks) > 5:
        recommendations.append({
            "code": "many_active_sessions",
            "message_en": "You have many active sessions; sign out "
                          "devices you no longer use.",
            "message_ar": "عندك جلسات نشطة كتير؛ اقفل الأجهزة اللي مش "
                          "بتستخدمها.",
        })
    if not recommendations:
        recommendations.append({
            "code": "looks_good",
            "message_en": "No urgent account actions. Keep rotating "
                          "vault keys on schedule.",
            "message_ar": "مفيش إجراءات عاجلة للحساب. كمّل تدوير مفاتيح "
                          "الخزنة في مواعيدها.",
        })
    created = user.created_at
    if created is not None and created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    return {
        "email_masked": mask_email(user.email),
        "email_verified": bool(user.email_verified),
        "account_age_days": max(0, (now - created).days) if created else 0,
        "active_sessions": len(active_risks),
        "total_sessions_shown": len(rows),
        "high_risk_sessions": sum(1 for risk in active_risks
                                  if risk["level"] == "high"),
        "medium_risk_sessions": sum(1 for risk in active_risks
                                    if risk["level"] == "medium"),
        "password_policy": password_policy(),
        "recommendations": recommendations,
    }


@router.delete("/auth/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_session(
    session_id: str,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    session = db.scalar(select(UserSession).where(
        UserSession.id == session_id, UserSession.user_id == user.id
    ))
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found.")
    if session.revoked_at is None:
        session.revoked_at = datetime.now(timezone.utc)
        db.add(AuditEvent(
            user_id=user.id, event_type="account.session_revoked",
            details={"device": session.device_label},
        ))
        db.commit()
    return None


# --- Password reset / email verification --------------------------------
# Tokens are random, stored only as SHA-256 hashes, single-use and expiring.
# Delivery needs a real mail provider; without one nothing is sent and the
# response says delivery is not configured instead of pretending otherwise.

class PasswordResetRequest(BaseModel):
    email: EmailStr


class PasswordResetConfirm(BaseModel):
    token: str = Field(min_length=20, max_length=200)
    new_password: str = Field(min_length=12, max_length=128)


class EmailVerifyConfirm(BaseModel):
    token: str = Field(min_length=20, max_length=200)


def _create_account_token(db: Session, user: User, purpose: str, ttl: timedelta) -> str:
    # A fresh request invalidates earlier unused tokens for the same purpose.
    now = datetime.now(timezone.utc)
    for old in db.scalars(select(AccountToken).where(
        AccountToken.user_id == user.id,
        AccountToken.purpose == purpose,
        AccountToken.used_at.is_(None),
    )).all():
        old.used_at = now
    raw = secrets.token_urlsafe(32)
    db.add(AccountToken(
        user_id=user.id, purpose=purpose, token_hash=_hash(raw),
        expires_at=now + ttl,
    ))
    return raw


def _consume_account_token(db: Session, raw: str, purpose: str) -> AccountToken:
    row = db.scalar(select(AccountToken).where(
        AccountToken.token_hash == _hash(raw.strip()),
        AccountToken.purpose == purpose,
    ))
    now = datetime.now(timezone.utc)
    if row is None or row.used_at is not None:
        raise HTTPException(status_code=400, detail="This link is invalid or already used.")
    expires = row.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if expires <= now:
        raise HTTPException(status_code=400, detail="This link has expired. Request a new one.")
    row.used_at = now
    return row


def _deliver(db: Session, user: User, purpose: str, raw: str) -> str:
    try:
        status_text = deliver_account_token(user.email, purpose, raw)
    except EmailNotConfigured:
        status_text = "not_configured"
    except EmailDeliveryError:
        status_text = "delivery_failed"
    db.add(AuditEvent(
        user_id=user.id, event_type=f"account.{purpose}_requested",
        details={"delivery": status_text},
    ))
    return status_text


@router.post("/auth/password-reset/request", status_code=status.HTTP_202_ACCEPTED)
def password_reset_request(payload: PasswordResetRequest, db: Session = Depends(get_db)):
    """Always generic: never reveals whether the account exists."""
    email = str(payload.email).strip().lower()
    user = db.scalar(select(User).where(User.email == email))
    delivery = "not_configured" if not email_configured() else "queued"
    if user is not None and user.is_active:
        raw = _create_account_token(
            db, user, "password_reset",
            timedelta(minutes=settings.password_reset_minutes),
        )
        delivery = _deliver(db, user, "password_reset", raw)
        db.commit()
    return {
        "message": "If an account exists for this email, a reset link will be sent.",
        "email_delivery": delivery,
    }


@router.post("/auth/password-reset/confirm", status_code=status.HTTP_204_NO_CONTENT)
def password_reset_confirm(payload: PasswordResetConfirm, db: Session = Depends(get_db)):
    # Check strength before consuming the single-use token, so a weak
    # choice does not burn the reset link.
    enforce_password_policy(payload.new_password)
    row = _consume_account_token(db, payload.token, "password_reset")
    user = db.get(User, row.user_id)
    if user is None or not user.is_active:
        raise HTTPException(status_code=400, detail="This link is invalid or already used.")
    enforce_password_policy(payload.new_password, user.email)
    user.password_hash = hash_password(payload.new_password)
    # Changing the password signs out every existing session.
    user.token_version = int(user.token_version or 0) + 1
    now = datetime.now(timezone.utc)
    for session in db.scalars(select(UserSession).where(
        UserSession.user_id == user.id, UserSession.revoked_at.is_(None)
    )).all():
        session.revoked_at = now
    db.add(AuditEvent(user_id=user.id, event_type="account.password_reset", details={}))
    db.commit()
    return None


@router.post("/auth/email-verify/request", status_code=status.HTTP_202_ACCEPTED)
def email_verify_request(
    user: User = Depends(current_user), db: Session = Depends(get_db)
):
    if user.email_verified:
        return {"message": "Email already verified.", "email_delivery": "already_verified"}
    raw = _create_account_token(
        db, user, "email_verify", timedelta(hours=settings.email_verify_hours)
    )
    delivery = _deliver(db, user, "email_verify", raw)
    db.commit()
    return {
        "message": "Verification link requested.",
        "email_delivery": delivery,
    }


@router.post("/auth/email-verify/confirm", status_code=status.HTTP_204_NO_CONTENT)
def email_verify_confirm(payload: EmailVerifyConfirm, db: Session = Depends(get_db)):
    row = _consume_account_token(db, payload.token, "email_verify")
    user = db.get(User, row.user_id)
    if user is None:
        raise HTTPException(status_code=400, detail="This link is invalid or already used.")
    user.email_verified = True
    user.email_verified_at = datetime.now(timezone.utc)
    db.add(AuditEvent(user_id=user.id, event_type="account.email_verified", details={}))
    db.commit()
    return None
