"""Encryption endpoints: per-user keys, envelopes, rotation, revocation.

Audit events carry labels, versions, sizes and fingerprints only --
never plaintext, ciphertext bodies, or key material.
"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from nova_api.db import get_db
from nova_api.models import AuditEvent, User
from nova_api.services import crypto as svc
from nova_api.services.dependencies import current_user

router = APIRouter()


class KeyPayload(BaseModel):
    label: str = Field(default="default", min_length=1, max_length=80)


class EncryptTextPayload(BaseModel):
    text: str = Field(min_length=1, max_length=svc.MAX_TEXT_BYTES)
    label: str = Field(default="default", min_length=1, max_length=80)
    redact_first: bool = False


class EncryptFilePayload(BaseModel):
    content_base64: str = Field(min_length=1, max_length=900_000)
    filename: str = Field(default="", max_length=160)
    label: str = Field(default="default", min_length=1, max_length=80)


class EnvelopePayload(BaseModel):
    envelope: dict


def _audit(db: Session, user: User, event: str, details: dict) -> None:
    db.add(AuditEvent(user_id=user.id, event_type=event, details=details))
    db.commit()


def _run(action):
    try:
        return action()
    except svc.CryptoNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except svc.CryptoError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/crypto/status")
def crypto_status(user: User = Depends(current_user),
                  db: Session = Depends(get_db)):
    return svc.status(db, user)


@router.get("/crypto/keys")
def list_keys(user: User = Depends(current_user),
              db: Session = Depends(get_db)):
    return {"keys": svc.list_keys(db, user)}


@router.post("/crypto/keys", status_code=201)
def create_key(payload: KeyPayload, user: User = Depends(current_user),
               db: Session = Depends(get_db)):
    key = _run(lambda: svc.create_key(db, user, payload.label))
    _audit(db, user, "crypto.key.created",
           {"label": key["label"], "version": key["version"],
            "fingerprint": key["fingerprint"]})
    return key


@router.post("/crypto/keys/{key_id}/rotate")
def rotate_key(key_id: str, user: User = Depends(current_user),
               db: Session = Depends(get_db)):
    result = _run(lambda: svc.rotate_key(db, user, key_id))
    _audit(db, user, "crypto.key.rotated",
           {"label": result["current"]["label"],
            "from_version": result["previous"]["version"],
            "to_version": result["current"]["version"]})
    return result


@router.post("/crypto/keys/{key_id}/revoke")
def revoke_key(key_id: str, user: User = Depends(current_user),
               db: Session = Depends(get_db)):
    key = _run(lambda: svc.revoke_key(db, user, key_id))
    _audit(db, user, "crypto.key.revoked",
           {"label": key["label"], "version": key["version"]})
    return key


@router.post("/crypto/encrypt")
def encrypt(payload: EncryptTextPayload,
            user: User = Depends(current_user),
            db: Session = Depends(get_db)):
    envelope = _run(lambda: svc.encrypt_text(
        db, user, payload.text, label=payload.label,
        redact_first=payload.redact_first))
    _audit(db, user, "crypto.encrypted",
           {"kind": "text", "key_label": envelope["key_label"],
            "key_version": envelope["key_version"],
            "plaintext_bytes": envelope["plaintext_bytes"],
            "stealth_findings": envelope["stealth"]["total"],
            "redacted_first": envelope["stealth"]["redacted_first"],
            "ciphertext_fingerprint": envelope["ciphertext_fingerprint"]})
    return envelope


@router.post("/crypto/decrypt")
def decrypt(payload: EnvelopePayload, user: User = Depends(current_user),
            db: Session = Depends(get_db)):
    result = _run(lambda: svc.decrypt_text(db, user, payload.envelope))
    _audit(db, user, "crypto.decrypted",
           {"kind": "text",
            "plaintext_bytes": result["plaintext_bytes"]})
    return result


@router.post("/crypto/encrypt-file")
def encrypt_file(payload: EncryptFilePayload,
                 user: User = Depends(current_user),
                 db: Session = Depends(get_db)):
    envelope = _run(lambda: svc.encrypt_file(
        db, user, payload.content_base64, filename=payload.filename,
        label=payload.label))
    _audit(db, user, "crypto.encrypted",
           {"kind": "file", "key_label": envelope["key_label"],
            "key_version": envelope["key_version"],
            "plaintext_bytes": envelope["plaintext_bytes"],
            "ciphertext_fingerprint": envelope["ciphertext_fingerprint"]})
    return envelope


@router.post("/crypto/decrypt-file")
def decrypt_file(payload: EnvelopePayload,
                 user: User = Depends(current_user),
                 db: Session = Depends(get_db)):
    result = _run(lambda: svc.decrypt_file(db, user, payload.envelope))
    _audit(db, user, "crypto.decrypted",
           {"kind": "file",
            "plaintext_bytes": result["plaintext_bytes"]})
    return result


@router.post("/crypto/verify")
def verify(payload: EnvelopePayload, user: User = Depends(current_user),
           db: Session = Depends(get_db)):
    result = _run(lambda: svc.verify_envelope(db, user, payload.envelope))
    _audit(db, user, "crypto.verified",
           {"valid": result["valid"],
            "plaintext_bytes": result["plaintext_bytes"]})
    return result
