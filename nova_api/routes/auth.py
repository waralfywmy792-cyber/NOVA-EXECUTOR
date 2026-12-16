"""Account registration, login, and server-side session revocation."""
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import select, delete
from sqlalchemy.orm import Session
from datetime import datetime, timezone
from nova_api.db import get_db
from nova_api.models import User, AuditEvent, RevokedAccessToken
from nova_api.schemas.auth import RegisterRequest, LoginRequest, AuthResponse
from nova_api.services.auth import (
    hash_password, verify_password, create_access_token,
    access_token_expiry, access_token_fingerprint,
)
from nova_api.services.dependencies import current_user, bearer
from nova_api.config import settings

router = APIRouter()

def _response(user: User, token: str) -> AuthResponse:
    return AuthResponse(access_token=token, expires_in=settings.auth_token_minutes*60,
                        user_id=user.id, email=user.email)

@router.post("/auth/register", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
def register(payload: RegisterRequest, db: Session = Depends(get_db)):
    email = str(payload.email).strip().lower()
    if db.scalar(select(User).where(User.email == email)):
        raise HTTPException(status_code=409, detail="An account with this email already exists.")
    user = User(email=email, password_hash=hash_password(payload.password))
    db.add(user)
    db.flush()
    token = create_access_token(user.id)
    db.add(AuditEvent(user_id=user.id, event_type="account.registered", details={}))
    db.commit()
    db.refresh(user)
    return _response(user, token)

@router.post("/auth/login", response_model=AuthResponse)
def login(payload: LoginRequest, db: Session = Depends(get_db)):
    email = str(payload.email).strip().lower()
    user = db.scalar(select(User).where(User.email == email))
    if not user or not user.is_active or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Email or password is incorrect.")
    token = create_access_token(user.id)
    db.add(AuditEvent(user_id=user.id, event_type="account.login", details={}))
    db.execute(delete(RevokedAccessToken).where(RevokedAccessToken.expires_at <= datetime.now(timezone.utc)))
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
    already_revoked = db.scalar(select(RevokedAccessToken.id).where(
        RevokedAccessToken.token_hash == fingerprint
    ))
    if already_revoked is None:
        db.add(RevokedAccessToken(
            token_hash=fingerprint, user_id=user.id,
            expires_at=access_token_expiry(token),
        ))
        db.add(AuditEvent(user_id=user.id, event_type="account.logout", details={}))
        db.commit()
