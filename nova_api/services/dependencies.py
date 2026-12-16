from typing import Annotated
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session
from nova_api.db import get_db
from nova_api.models import User, RevokedAccessToken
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
    return user
