from typing import Annotated
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session
from nova_api.db import get_db
from datetime import datetime, timedelta, timezone
from nova_api.models import User, RevokedAccessToken, UserSession
from nova_api.services.auth import read_access_token_claims, access_token_fingerprint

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
