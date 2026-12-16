"""Per-user encrypted provider-secret storage. Secret values are never returned by API responses."""
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session
from nova_api.db import get_db
from nova_api.models import VaultSecret, AuditEvent, User
from nova_api.services.dependencies import current_user
from nova_api.services.vault import encrypt_secret, VaultNotConfigured

router = APIRouter()

class SecretCreate(BaseModel):
    provider: str = Field(pattern=r"^(openai|openai_compatible)$")
    label: str = Field(default="default", min_length=1, max_length=80)
    value: str = Field(min_length=20, max_length=500)

@router.get("/vault/secrets")
def list_secrets(user: User = Depends(current_user), db: Session = Depends(get_db)):
    rows = db.scalars(select(VaultSecret).where(VaultSecret.user_id == user.id).order_by(VaultSecret.created_at.desc())).all()
    return [{"id":x.id,"provider":x.provider,"label":x.label,"created_at":x.created_at.isoformat()} for x in rows]

@router.post("/vault/secrets", status_code=201)
def save_secret(payload: SecretCreate, user: User = Depends(current_user), db: Session = Depends(get_db)):
    try:
        encrypted = encrypt_secret(payload.value)
    except VaultNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    secret = db.scalar(select(VaultSecret).where(
        VaultSecret.user_id == user.id,
        VaultSecret.provider == payload.provider,
        VaultSecret.label == payload.label
    ))
    if secret is None:
        secret = VaultSecret(user_id=user.id, provider=payload.provider, label=payload.label, encrypted_value=encrypted)
        db.add(secret)
    else:
        secret.encrypted_value = encrypted
        secret.updated_at = datetime.now(timezone.utc)
    db.add(AuditEvent(user_id=user.id,event_type="vault.secret.saved",details={"provider":payload.provider,"label":payload.label}))
    db.commit()
    db.refresh(secret)
    return {"id":secret.id,"provider":secret.provider,"label":secret.label,"stored":True}

@router.delete("/vault/secrets/{secret_id}", status_code=204)
def delete_secret(secret_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    secret = db.scalar(select(VaultSecret).where(VaultSecret.id == secret_id, VaultSecret.user_id == user.id))
    if secret is None:
        raise HTTPException(status_code=404, detail="Secret not found.")
    db.add(AuditEvent(user_id=user.id,event_type="vault.secret.deleted",details={"provider":secret.provider,"label":secret.label}))
    db.delete(secret)
    db.commit()
    return None
