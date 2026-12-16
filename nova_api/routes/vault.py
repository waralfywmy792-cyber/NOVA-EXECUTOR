"""Per-user encrypted provider secrets: save, rotate, revoke, delete.

Secret values are never returned by any API response, and every change is
written to the audit log without the value itself.
"""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from nova_api.db import get_db
from nova_api.models import AuditEvent, User, VaultSecret
from nova_api.services.dependencies import current_user
from nova_api.services.vault import (
    VaultNotConfigured,
    assess_secret_value,
    decrypt_secret,
    encrypt_secret,
    normalize_secret_label,
    rotation_plan,
    secret_age_info,
    secret_values_match,
    vault_health,
    vault_key_configured,
    vault_key_fingerprint,
)

# A vault is for a handful of provider keys, not bulk storage; the cap
# bounds encryption work and list sizes per account.
MAX_SECRETS_PER_USER = 50

router = APIRouter()


class SecretCreate(BaseModel):
    provider: str = Field(pattern=r"^(openai|openai_compatible)$")
    label: str = Field(default="default", min_length=1, max_length=80)
    value: str = Field(min_length=20, max_length=500)


class SecretRotate(BaseModel):
    value: str = Field(min_length=20, max_length=500)
    # Rotating a revoked secret reactivates it; that must be an
    # explicit choice, never a side effect of a stale client retry.
    reactivate: bool = False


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
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _reject_unusable(value: str, provider: str) -> dict:
    """Refuse material that must never be stored as a provider key."""
    assessment = assess_secret_value(value, provider)
    codes = {warning["code"] for warning in assessment["warnings"]}
    if codes & {"private_key_material", "control_characters"}:
        raise HTTPException(
            status_code=422,
            detail="This value cannot be stored as a provider key.",
        )
    return assessment


def _duplicate_labels(db: Session, user: User, value: str,
                      exclude_id: str | None = None) -> list[str]:
    """Labels of the user's other secrets holding this exact value.

    Comparison happens server-side on decrypted values with a
    constant-time check; only labels come back, never a value.
    """
    labels = []
    rows = db.scalars(select(VaultSecret).where(
        VaultSecret.user_id == user.id)).all()
    for row in rows:
        if exclude_id is not None and row.id == exclude_id:
            continue
        try:
            stored = decrypt_secret(row.encrypted_value)
        except ValueError:
            continue
        if secret_values_match(stored, value):
            labels.append(row.label)
    return labels


def _same_value(secret: VaultSecret, value: str) -> bool:
    try:
        return secret_values_match(
            decrypt_secret(secret.encrypted_value), value)
    except ValueError:
        return False


@router.get("/vault/secrets")
def list_secrets(status_filter: str | None = None,
                 provider: str | None = Query(default=None, max_length=40),
                 limit: int = Query(default=100, ge=1, le=200),
                 offset: int = Query(default=0, ge=0),
                 user: User = Depends(current_user),
                 db: Session = Depends(get_db)):
    query = select(VaultSecret).where(VaultSecret.user_id == user.id)
    if provider is not None:
        query = query.where(VaultSecret.provider == provider)
    rows = db.scalars(
        query.order_by(VaultSecret.created_at.desc())
        .limit(limit).offset(offset)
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
    return {
        **vault_health([_public(row) for row in rows]),
        "vault_configured": vault_key_configured(),
        "vault_key_fingerprint": vault_key_fingerprint(),
        "max_secrets_per_user": MAX_SECRETS_PER_USER,
    }


@router.get("/vault/rotation-plan")
def vault_rotation_plan(user: User = Depends(current_user),
                        db: Session = Depends(get_db)):
    """What this user should rotate, most urgent first; no values."""
    rows = db.scalars(
        select(VaultSecret).where(VaultSecret.user_id == user.id)
    ).all()
    return rotation_plan([_public(row) for row in rows])


@router.get("/vault/secrets/{secret_id}")
def get_secret(secret_id: str, user: User = Depends(current_user),
               db: Session = Depends(get_db)):
    return _public(_own_secret(db, user, secret_id))


@router.post("/vault/secrets", status_code=201)
def save_secret(payload: SecretCreate, user: User = Depends(current_user), db: Session = Depends(get_db)):
    try:
        label = normalize_secret_label(payload.label)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    assessment = _reject_unusable(payload.value, payload.provider)
    encrypted = _encrypt(payload.value)
    # One row per provider+label, matched case-insensitively so
    # "Default" cannot shadow "default" as a second, forgotten key.
    secret = None
    for row in db.scalars(select(VaultSecret).where(
        VaultSecret.user_id == user.id,
        VaultSecret.provider == payload.provider,
    )).all():
        if row.label.casefold() == label.casefold():
            secret = row
            break
    now = datetime.now(timezone.utc)
    if secret is None:
        total = db.scalar(select(func.count(VaultSecret.id)).where(
            VaultSecret.user_id == user.id)) or 0
        if total >= MAX_SECRETS_PER_USER:
            raise HTTPException(
                status_code=409,
                detail=f"Vault limit reached ({MAX_SECRETS_PER_USER} "
                       "secrets); delete one before adding another.")
        secret = VaultSecret(user_id=user.id, provider=payload.provider, label=label, encrypted_value=encrypted)
        db.add(secret)
    else:
        if _same_value(secret, payload.value):
            raise HTTPException(
                status_code=409,
                detail="This exact value is already stored under "
                       "this label; rotation must use a new value.")
        secret.encrypted_value = encrypted
        secret.is_active = True
        secret.revoked_at = None
        secret.rotated_at = now
        secret.updated_at = now
    db.flush()
    duplicates = _duplicate_labels(
        db, user, payload.value, exclude_id=secret.id)
    db.add(AuditEvent(user_id=user.id, event_type="vault.secret.saved", details={"provider": payload.provider, "label": label}))
    db.commit()
    db.refresh(secret)
    warnings = list(assessment["warnings"])
    if duplicates:
        warnings.append({
            "code": "duplicate_value",
            "message_en": "The same value is also stored under: "
                          + ", ".join(duplicates),
            "message_ar": "نفس القيمة متخزنة كمان تحت: "
                          + "، ".join(duplicates),
        })
    return {**_public(secret), "stored": True,
            "value_warnings": warnings}


@router.post("/vault/secrets/{secret_id}/rotate")
def rotate_secret(secret_id: str, payload: SecretRotate, user: User = Depends(current_user), db: Session = Depends(get_db)):
    secret = _own_secret(db, user, secret_id)
    if not secret.is_active and not payload.reactivate:
        raise HTTPException(
            status_code=409,
            detail="This secret is revoked; pass reactivate=true to "
                   "rotate it back into service.")
    assessment = _reject_unusable(payload.value, secret.provider)
    if _same_value(secret, payload.value):
        raise HTTPException(
            status_code=409,
            detail="Rotation must use a new value, not the current one.")
    secret.encrypted_value = _encrypt(payload.value)
    secret.is_active = True
    secret.revoked_at = None
    secret.rotated_at = datetime.now(timezone.utc)
    secret.updated_at = secret.rotated_at
    db.add(AuditEvent(user_id=user.id, event_type="vault.secret.rotated", details={"provider": secret.provider, "label": secret.label}))
    db.commit()
    db.refresh(secret)
    return {**_public(secret), "rotated": True,
            "value_warnings": assessment["warnings"]}


@router.post("/vault/secrets/{secret_id}/verify")
def verify_secret(secret_id: str, user: User = Depends(current_user),
                  db: Session = Depends(get_db)):
    """Confirm the stored value still decrypts, without returning it.

    Catches a swapped vault key or a corrupted row while the owner can
    still re-enter the key, instead of at the next provider call.
    """
    secret = _own_secret(db, user, secret_id)
    try:
        value = decrypt_secret(secret.encrypted_value)
        decryptable = True
    except ValueError:
        value = ""
        decryptable = False
    assessment = assess_secret_value(value, secret.provider) \
        if decryptable else {"warnings": [], "looks_usable": False}
    db.add(AuditEvent(
        user_id=user.id, event_type="vault.secret.verified",
        details={"provider": secret.provider, "label": secret.label,
                 "decryptable": decryptable}))
    db.commit()
    return {
        **_public(secret),
        "decryptable": decryptable,
        "looks_usable": assessment["looks_usable"],
        "value_warnings": assessment["warnings"],
        "vault_key_fingerprint": vault_key_fingerprint(),
    }


@router.post("/vault/secrets/{secret_id}/revoke")
def revoke_secret(secret_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    secret = _own_secret(db, user, secret_id)
    already_revoked = not secret.is_active
    if not already_revoked:
        secret.is_active = False
        secret.revoked_at = datetime.now(timezone.utc)
        secret.updated_at = secret.revoked_at
        db.add(AuditEvent(user_id=user.id, event_type="vault.secret.revoked", details={"provider": secret.provider, "label": secret.label}))
        db.commit()
        db.refresh(secret)
    return {**_public(secret), "revoked": True,
            "already_revoked": already_revoked}


@router.delete("/vault/secrets/{secret_id}", status_code=204)
def delete_secret(secret_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    secret = _own_secret(db, user, secret_id)
    db.add(AuditEvent(user_id=user.id, event_type="vault.secret.deleted", details={"provider": secret.provider, "label": secret.label}))
    db.delete(secret)
    db.commit()
    return None


# ---------------------------------------------------------------------------
# Metadata export, provider summary, own audit trail and bulk revoke.
# Export is metadata only by construction: it reuses _public, which has
# never carried a secret value, so an exported file cannot leak a key.
# ---------------------------------------------------------------------------


class SecretBulkRevoke(BaseModel):
    secret_ids: list[str] = Field(min_length=1, max_length=50)


def _own_secrets(db: Session, user: User) -> list[VaultSecret]:
    return db.scalars(
        select(VaultSecret).where(VaultSecret.user_id == user.id)
        .order_by(VaultSecret.provider, VaultSecret.label)).all()


@router.get("/vault/export")
def export_vault_metadata(user: User = Depends(current_user),
                          db: Session = Depends(get_db)):
    """Portable inventory of the caller's keys: labels and health only."""
    rows = _own_secrets(db, user)
    return {
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "count": len(rows),
        "active": sum(1 for row in rows if row.is_active),
        "vault_configured": vault_key_configured(),
        "vault_key_fingerprint": vault_key_fingerprint(),
        "secrets": [_public(row) for row in rows],
        "contains_secret_values": False,
    }


@router.get("/vault/providers")
def vault_provider_summary(user: User = Depends(current_user),
                           db: Session = Depends(get_db)):
    """Per-provider counts and rotation pressure for the owner only."""
    rows = _own_secrets(db, user)
    providers: dict[str, dict] = {}
    for row in rows:
        public = _public(row)
        bucket = providers.setdefault(row.provider, {
            "provider": row.provider, "total": 0, "active": 0,
            "revoked": 0, "overdue": 0, "due_soon": 0,
            "labels": [],
        })
        bucket["total"] += 1
        bucket["active"] += 1 if row.is_active else 0
        bucket["revoked"] += 0 if row.is_active else 1
        if public["rotation_status"] in {"overdue", "due_soon"}:
            bucket[public["rotation_status"]] += 1
        bucket["labels"].append(row.label)
    return {
        "providers": [providers[key] for key in sorted(providers)],
        "total": len(rows),
        "max_secrets_per_user": MAX_SECRETS_PER_USER,
        "remaining_slots": max(0, MAX_SECRETS_PER_USER - len(rows)),
    }


@router.get("/vault/audit")
def vault_audit(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """The caller's vault events; details carry provider/label only."""
    rows = db.scalars(
        select(AuditEvent)
        .where(AuditEvent.user_id == user.id,
               AuditEvent.event_type.like("vault.%"))
        .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
        .limit(limit).offset(offset)).all()
    events = [{
        "id": row.id,
        "event_type": row.event_type,
        "provider": (row.details or {}).get("provider"),
        "label": (row.details or {}).get("label"),
        "created_at": row.created_at.isoformat(),
    } for row in rows]
    by_type: dict[str, int] = {}
    for event in events:
        by_type[event["event_type"]] = by_type.get(
            event["event_type"], 0) + 1
    return {"events": events, "count": len(events),
            "by_event_type": by_type}


@router.post("/vault/secrets/bulk-revoke")
def bulk_revoke_secrets(payload: SecretBulkRevoke,
                        user: User = Depends(current_user),
                        db: Session = Depends(get_db)):
    """Revoke several own secrets at once; foreign ids are skipped.

    Each id is reported individually so a stale client list cannot
    silently half-apply, and already-revoked keys stay revoked without
    pretending a second revocation happened.
    """
    revoked, skipped = [], []
    seen: set[str] = set()
    now = datetime.now(timezone.utc)
    for secret_id in payload.secret_ids:
        key = str(secret_id)
        if key in seen:
            skipped.append({"id": key, "reason": "duplicate"})
            continue
        seen.add(key)
        secret = db.scalar(select(VaultSecret).where(
            VaultSecret.id == key, VaultSecret.user_id == user.id))
        if secret is None:
            skipped.append({"id": key, "reason": "not_found"})
            continue
        if not secret.is_active:
            skipped.append({"id": key, "reason": "already_revoked"})
            continue
        secret.is_active = False
        secret.revoked_at = now
        secret.updated_at = now
        db.add(AuditEvent(
            user_id=user.id, event_type="vault.secret.revoked",
            details={"provider": secret.provider,
                     "label": secret.label, "bulk": True}))
        revoked.append(key)
    db.commit()
    return {"revoked": revoked, "revoked_count": len(revoked),
            "skipped": skipped}
