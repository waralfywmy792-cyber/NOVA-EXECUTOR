"""Encryption system: per-user keys, AES-256-GCM envelopes, rotation.

Design
------
* Every user owns versioned data-encryption keys (DEKs).  A DEK is
  generated server-side, then wrapped (encrypted) with the NOVA VAULT
  master key before it is stored, so the database never holds a raw
  key and the API never returns one.
* Encryption produces a self-describing envelope: algorithm, key id,
  key version, nonce, ciphertext, and verification fingerprints.
  AES-GCM authentication means any tampering with the ciphertext is
  detected and decryption is refused.
* Rotation mints a new active version and retires the old one:
  retired keys can still decrypt old envelopes but cannot encrypt.
  Revoked keys can do neither.
* The Stealth system scans plaintext before encryption and reports
  only categories/counts; with ``redact_first`` the redacted text is
  what gets encrypted.  Plaintext and key material never enter audit
  details, logs, or error messages.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
from datetime import datetime, timezone

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import select
from sqlalchemy.orm import Session

from nova_api.models import EncryptionKey, User
from nova_api.services import stealth
from nova_api.services.vault import (
    VaultNotConfigured,
    decrypt_secret,
    encrypt_secret,
    vault_key_configured,
    vault_key_fingerprint,
)

ALGORITHM = "AES-256-GCM"
ENVELOPE_VERSION = 1
MAX_TEXT_BYTES = 256 * 1024
MAX_FILE_BYTES = 512 * 1024
MAX_LABEL_CHARS = 80
KEY_BYTES = 32
NONCE_BYTES = 12


class CryptoError(ValueError):
    """Caller-facing encryption failure; never carries secret values."""


class CryptoNotConfigured(CryptoError):
    """The vault master key is missing, so DEKs cannot be wrapped."""


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _unb64(value: str, field: str) -> bytes:
    if not isinstance(value, str) or not value:
        raise CryptoError(f"Envelope field '{field}' is missing.")
    try:
        return base64.b64decode(value.encode("ascii"), validate=True)
    except (ValueError, UnicodeEncodeError) as exc:
        raise CryptoError(f"Envelope field '{field}' is not valid base64.") from exc


def _fingerprint(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _hmac_fingerprint(key: bytes, raw: bytes) -> str:
    return hmac.new(key, raw, hashlib.sha256).hexdigest()


def _wrap_dek(dek: bytes) -> str:
    try:
        return encrypt_secret(_b64(dek))
    except VaultNotConfigured as exc:
        raise CryptoNotConfigured(
            "NOVA_VAULT_ENCRYPTION_KEY is not configured; per-user "
            "encryption keys cannot be wrapped or stored.") from exc


def _unwrap_dek(row: EncryptionKey) -> bytes:
    try:
        dek = _unb64(decrypt_secret(row.wrapped_key), "wrapped_key")
    except (ValueError, CryptoError) as exc:
        raise CryptoError(
            "Stored key could not be unwrapped; check the vault key.") from exc
    if len(dek) != KEY_BYTES:
        raise CryptoError("Stored key has an unexpected length.")
    return dek


def _public(row: EncryptionKey) -> dict:
    """Metadata only: no wrapped or raw key material, ever."""
    return {
        "id": row.id,
        "label": row.label,
        "version": row.version,
        "status": row.status,
        "algorithm": ALGORITHM,
        "fingerprint": row.fingerprint,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "rotated_at": row.rotated_at.isoformat() if row.rotated_at else None,
        "revoked_at": row.revoked_at.isoformat() if row.revoked_at else None,
        "last_used_at": row.last_used_at.isoformat() if row.last_used_at else None,
        "uses": row.uses,
    }


def status(db: Session, user: User) -> dict:
    rows = db.scalars(select(EncryptionKey).where(
        EncryptionKey.user_id == user.id)).all()
    counts = {"active": 0, "retired": 0, "revoked": 0}
    for row in rows:
        if row.status in counts:
            counts[row.status] += 1
    return {
        "algorithm": ALGORITHM,
        "vault_master_key_configured": vault_key_configured(),
        "vault_master_key_fingerprint": vault_key_fingerprint(),
        "keys": counts,
        "limits": {"max_text_bytes": MAX_TEXT_BYTES,
                   "max_file_bytes": MAX_FILE_BYTES},
        "summary_ar": (
            f"مفاتيح نشطة: {counts['active']}، متقاعدة: {counts['retired']}، "
            f"ملغية: {counts['revoked']}."),
    }


def list_keys(db: Session, user: User) -> list[dict]:
    rows = db.scalars(select(EncryptionKey).where(
        EncryptionKey.user_id == user.id)
        .order_by(EncryptionKey.label, EncryptionKey.version)).all()
    return [_public(row) for row in rows]


def _clean_label(label: str) -> str:
    cleaned = " ".join((label or "").split()).strip()
    if not cleaned or len(cleaned) > MAX_LABEL_CHARS:
        raise CryptoError(
            f"Label must be 1-{MAX_LABEL_CHARS} characters.")
    if any(ord(char) < 32 or ord(char) == 127 for char in cleaned):
        raise CryptoError("Label must not contain control characters.")
    return cleaned


def create_key(db: Session, user: User, label: str = "default") -> dict:
    label = _clean_label(label)
    existing = db.scalar(select(EncryptionKey).where(
        EncryptionKey.user_id == user.id,
        EncryptionKey.label == label,
        EncryptionKey.status == "active"))
    if existing is not None:
        raise CryptoError(
            "An active key with this label already exists; rotate it instead.")
    latest = db.scalar(select(EncryptionKey).where(
        EncryptionKey.user_id == user.id, EncryptionKey.label == label)
        .order_by(EncryptionKey.version.desc()))
    dek = os.urandom(KEY_BYTES)
    row = EncryptionKey(
        user_id=user.id, label=label,
        version=(latest.version + 1) if latest else 1,
        wrapped_key=_wrap_dek(dek), fingerprint=_fingerprint(dek)[:32],
        status="active")
    db.add(row)
    db.commit()
    db.refresh(row)
    return _public(row)


def _own_key(db: Session, user: User, key_id: str) -> EncryptionKey:
    row = db.scalar(select(EncryptionKey).where(
        EncryptionKey.id == key_id, EncryptionKey.user_id == user.id))
    if row is None:
        raise CryptoError("Encryption key not found.")
    return row


def _active_key(db: Session, user: User, label: str) -> EncryptionKey:
    row = db.scalar(select(EncryptionKey).where(
        EncryptionKey.user_id == user.id, EncryptionKey.label == label,
        EncryptionKey.status == "active"))
    if row is None:
        raise CryptoError(
            "No active encryption key with this label; create one first.")
    return row


def rotate_key(db: Session, user: User, key_id: str) -> dict:
    """Mint a new active version; the old one retires to decrypt-only."""
    old = _own_key(db, user, key_id)
    if old.status == "revoked":
        raise CryptoError("A revoked key cannot be rotated.")
    if old.status != "active":
        raise CryptoError("Only the active key version can be rotated.")
    dek = os.urandom(KEY_BYTES)
    now = datetime.now(timezone.utc)
    new = EncryptionKey(
        user_id=user.id, label=old.label, version=old.version + 1,
        wrapped_key=_wrap_dek(dek), fingerprint=_fingerprint(dek)[:32],
        status="active", rotated_at=now)
    old.status = "retired"
    old.rotated_at = now
    db.add(new)
    db.commit()
    db.refresh(new)
    return {"previous": _public(old), "current": _public(new)}


def revoke_key(db: Session, user: User, key_id: str) -> dict:
    row = _own_key(db, user, key_id)
    if row.status == "revoked":
        raise CryptoError("Key is already revoked.")
    row.status = "revoked"
    row.revoked_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(row)
    return _public(row)


def _stealth_scan(text: str) -> dict:
    findings = stealth.scan(text)
    counts: dict[str, int] = {}
    for finding in findings:
        counts[finding.category] = counts.get(finding.category, 0) + 1
    return {"categories": counts, "total": sum(counts.values())}


def encrypt_bytes(db: Session, user: User, raw: bytes, *,
                  label: str = "default", kind: str = "text",
                  filename: str = "") -> dict:
    limit = MAX_FILE_BYTES if kind == "file" else MAX_TEXT_BYTES
    if not raw:
        raise CryptoError("Nothing to encrypt: input is empty.")
    if len(raw) > limit:
        raise CryptoError(f"Input is too large (max {limit} bytes).")
    row = _active_key(db, user, _clean_label(label))
    dek = _unwrap_dek(row)
    nonce = os.urandom(NONCE_BYTES)
    aad = f"nova-crypto:v{ENVELOPE_VERSION}:{row.id}:{row.version}".encode()
    ciphertext = AESGCM(dek).encrypt(nonce, raw, aad)
    row.uses += 1
    row.last_used_at = datetime.now(timezone.utc)
    db.commit()
    return {
        "envelope_version": ENVELOPE_VERSION,
        "algorithm": ALGORITHM,
        "kind": kind,
        "filename": filename[:160],
        "key_id": row.id,
        "key_label": row.label,
        "key_version": row.version,
        "nonce": _b64(nonce),
        "ciphertext": _b64(ciphertext),
        "plaintext_bytes": len(raw),
        "ciphertext_bytes": len(ciphertext),
        "ciphertext_fingerprint": _fingerprint(ciphertext),
        "plaintext_fingerprint": _hmac_fingerprint(dek, raw),
    }


def encrypt_text(db: Session, user: User, text: str, *,
                 label: str = "default", redact_first: bool = False) -> dict:
    if not isinstance(text, str) or not text:
        raise CryptoError("Text to encrypt must not be empty.")
    scan = _stealth_scan(text)
    payload = text
    redacted = False
    if redact_first and scan["total"]:
        payload = stealth.redact(text).text
        redacted = True
    envelope = encrypt_bytes(db, user, payload.encode("utf-8"),
                             label=label, kind="text")
    envelope["stealth"] = {**scan, "redacted_first": redacted}
    envelope["summary_ar"] = (
        "اتشفر النص بنجاح." if not scan["total"] else
        f"اتشفر النص، ونظام التخفي لقى {scan['total']} عنصر حساس"
        + (" واتخفى قبل التشفير." if redacted else " جوه النص المشفر."))
    return envelope


def encrypt_file(db: Session, user: User, content_b64: str, *,
                 filename: str = "", label: str = "default") -> dict:
    raw = _unb64(content_b64, "content_base64")
    return encrypt_bytes(db, user, raw, label=label, kind="file",
                         filename=filename or "")


def _envelope_key(db: Session, user: User, envelope: dict) -> EncryptionKey:
    if not isinstance(envelope, dict):
        raise CryptoError("Envelope must be an object.")
    if envelope.get("algorithm") != ALGORITHM:
        raise CryptoError("Unsupported envelope algorithm.")
    if envelope.get("envelope_version") != ENVELOPE_VERSION:
        raise CryptoError("Unsupported envelope version.")
    row = _own_key(db, user, str(envelope.get("key_id") or ""))
    if row.version != envelope.get("key_version"):
        raise CryptoError("Envelope key version does not match the key.")
    if row.status == "revoked":
        raise CryptoError("This key is revoked; decryption is refused.")
    return row


def decrypt_bytes(db: Session, user: User, envelope: dict) -> bytes:
    row = _envelope_key(db, user, envelope)
    nonce = _unb64(envelope.get("nonce", ""), "nonce")
    ciphertext = _unb64(envelope.get("ciphertext", ""), "ciphertext")
    if len(nonce) != NONCE_BYTES:
        raise CryptoError("Envelope nonce has an unexpected length.")
    if not ciphertext or len(ciphertext) > MAX_FILE_BYTES + 64:
        raise CryptoError("Envelope ciphertext size is implausible.")
    expected = envelope.get("ciphertext_fingerprint")
    if expected and not hmac.compare_digest(
            str(expected), _fingerprint(ciphertext)):
        raise CryptoError(
            "Ciphertext fingerprint mismatch; the envelope was tampered with.")
    dek = _unwrap_dek(row)
    aad = f"nova-crypto:v{ENVELOPE_VERSION}:{row.id}:{row.version}".encode()
    try:
        raw = AESGCM(dek).decrypt(nonce, ciphertext, aad)
    except InvalidTag as exc:
        raise CryptoError(
            "Decryption failed authentication; the ciphertext was "
            "tampered with or the key is wrong.") from exc
    expected_plain = envelope.get("plaintext_fingerprint")
    if expected_plain and not hmac.compare_digest(
            str(expected_plain), _hmac_fingerprint(dek, raw)):
        raise CryptoError("Plaintext fingerprint mismatch after decryption.")
    row.uses += 1
    row.last_used_at = datetime.now(timezone.utc)
    db.commit()
    return raw


def decrypt_text(db: Session, user: User, envelope: dict) -> dict:
    raw = decrypt_bytes(db, user, envelope)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CryptoError("Decrypted content is not UTF-8 text.") from exc
    return {"text": text, "plaintext_bytes": len(raw),
            "summary_ar": "اتفك التشفير بنجاح وتطابقت البصمات."}


def decrypt_file(db: Session, user: User, envelope: dict) -> dict:
    raw = decrypt_bytes(db, user, envelope)
    return {"filename": str(envelope.get("filename") or "")[:160],
            "content_base64": _b64(raw), "plaintext_bytes": len(raw),
            "summary_ar": "اتفك تشفير الملف بنجاح وتطابقت البصمات."}


def verify_envelope(db: Session, user: User, envelope: dict) -> dict:
    """Fingerprint/authentication check without returning plaintext."""
    raw = decrypt_bytes(db, user, envelope)
    return {"valid": True, "plaintext_bytes": len(raw),
            "ciphertext_fingerprint": envelope.get("ciphertext_fingerprint"),
            "summary_ar": "المظروف سليم: البصمات والمصادقة متطابقة."}
