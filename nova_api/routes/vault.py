"""Per-user encrypted provider secrets: save, rotate, revoke, delete.

Secret values are never returned by any API response, and every change is
written to the audit log without the value itself.
"""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from nova_api.db import get_db
from nova_api.models import AuditEvent, User, VaultSecret
from nova_api.services.dependencies import current_user
from nova_api.services.vault import (
    VaultNotConfigured,
    assess_secret_value,
    encrypt_secret,
    secret_age_info,
    vault_health,
)

router = APIRouter()


class SecretCreate(BaseModel):
    provider: str = Field(pattern=r"^(openai|openai_compatible)$")
    label: str = Field(default="default", min_length=1, max_length=80)
    value: str = Field(min_length=20, max_length=500)


class SecretRotate(BaseModel):
    value: str = Field(min_length=20, max_length=500)


def _public(secret: VaultSecret) -> dict:
    """Metadata plus age/rotation health; never the secret value."""
    return {
        "id": secret.id,
        "provider": secret.provider,
        "label": secret.label,
        "is_active": bool(secret.is_active),
        "created_at": secret.created_at.isoformat(),
        "updated_at": secret.updated_at.isoformat(),
        "rotated_at": secret.rotated_at.isoformat() if secret.rotated_at else None,
        "revoked_at": secret.revoked_at.isoformat() if secret.revoked_at else None,
        **secret_age_info(
            created_at=secret.created_at,
            rotated_at=secret.rotated_at,
            revoked_at=secret.revoked_at,
            is_active=bool(secret.is_active),
        ),
    }


def _own_secret(db: Session, user: User, secret_id: str) -> VaultSecret:
    secret = db.scalar(select(VaultSecret).where(
        VaultSecret.id == secret_id, VaultSecret.user_id == user.id
    ))
    if secret is None:
        raise HTTPException(status_code=404, detail="Secret not found.")
    return secret


def _encrypt(value: str) -> str:
    try:
        return encrypt_secret(value)
    except VaultNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/vault/secrets")
def list_secrets(status_filter: str | None = None,
                 user: User = Depends(current_user),
                 db: Session = Depends(get_db)):
    rows = db.scalars(
        select(VaultSecret)
        .where(VaultSecret.user_id == user.id)
        .order_by(VaultSecret.created_at.desc())
    ).all()
    public = [_public(row) for row in rows]
    if status_filter is not None:
        allowed = {"active", "revoked", "fresh", "due_soon", "overdue"}
        if status_filter not in allowed:
            raise HTTPException(
                status_code=422,
                detail="status_filter must be one of: "
                       + ", ".join(sorted(allowed)),
            )
        if status_filter == "active":
            public = [row for row in public if row["is_active"]]
        else:
            public = [row for row in public
                      if row["rotation_status"] == status_filter]
    return public


@router.get("/vault/health")
def vault_health_summary(user: User = Depends(current_user),
                         db: Session = Depends(get_db)):
    """Rotation alerts for this user's keys only; no values, ever."""
    rows = db.scalars(
        select(VaultSecret).where(VaultSecret.user_id == user.id)
    ).all()
    return vault_health([_public(row) for row in rows])


@router.get("/vault/secrets/{secret_id}")
def get_secret(secret_id: str, user: User = Depends(current_user),
               db: Session = Depends(get_db)):
    return _public(_own_secret(db, user, secret_id))


@router.post("/vault/secrets", status_code=201)
def save_secret(payload: SecretCreate, user: User = Depends(current_user), db: Session = Depends(get_db)):
    encrypted = _encrypt(payload.value)
    secret = db.scalar(select(VaultSecret).where(
        VaultSecret.user_id == user.id,
        VaultSecret.provider == payload.provider,
        VaultSecret.label == payload.label,
    ))
    now = datetime.now(timezone.utc)
    if secret is None:
        secret = VaultSecret(user_id=user.id, provider=payload.provider, label=payload.label, encrypted_value=encrypted)
        db.add(secret)
    else:
        secret.encrypted_value = encrypted
        secret.is_active = True
        secret.revoked_at = None
        secret.rotated_at = now
        secret.updated_at = now
    db.add(AuditEvent(user_id=user.id, event_type="vault.secret.saved", details={"provider": payload.provider, "label": payload.label}))
    db.commit()
    db.refresh(secret)
    assessment = assess_secret_value(payload.value, payload.provider)
    return {**_public(secret), "stored": True,
            "value_warnings": assessment["warnings"]}


@router.post("/vault/secrets/{secret_id}/rotate")
def rotate_secret(secret_id: str, payload: SecretRotate, user: User = Depends(current_user), db: Session = Depends(get_db)):
    secret = _own_secret(db, user, secret_id)
    secret.encrypted_value = _encrypt(payload.value)
    secret.is_active = True
    secret.revoked_at = None
    secret.rotated_at = datetime.now(timezone.utc)
    secret.updated_at = secret.rotated_at
    db.add(AuditEvent(user_id=user.id, event_type="vault.secret.rotated", details={"provider": secret.provider, "label": secret.label}))
    db.commit()
    db.refresh(secret)
    assessment = assess_secret_value(payload.value, secret.provider)
    return {**_public(secret), "rotated": True,
            "value_warnings": assessment["warnings"]}


@router.post("/vault/secrets/{secret_id}/revoke")
def revoke_secret(secret_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    secret = _own_secret(db, user, secret_id)
    secret.is_active = False
    secret.revoked_at = datetime.now(timezone.utc)
    secret.updated_at = secret.revoked_at
    db.add(AuditEvent(user_id=user.id, event_type="vault.secret.revoked", details={"provider": secret.provider, "label": secret.label}))
    db.commit()
    db.refresh(secret)
    return {**_public(secret), "revoked": True}


@router.delete("/vault/secrets/{secret_id}", status_code=204)
def delete_secret(secret_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    secret = _own_secret(db, user, secret_id)
    db.add(AuditEvent(user_id=user.id, event_type="vault.secret.deleted", details={"provider": secret.provider, "label": secret.label}))
    db.delete(secret)
    db.commit()
    return None
