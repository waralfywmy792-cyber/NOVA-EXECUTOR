"""Encryption primitives for NOVA VAULT. Persistence and key provisioning remain setup tasks."""
from cryptography.fernet import Fernet, InvalidToken
from nova_api.config import settings
class VaultNotConfigured(RuntimeError):
    pass
def _fernet() -> Fernet:
    key = settings.vault_encryption_key
    if not key:
        raise VaultNotConfigured("NOVA_VAULT_ENCRYPTION_KEY is not configured.")
    try:
        return Fernet(key.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise VaultNotConfigured("NOVA_VAULT_ENCRYPTION_KEY must be a valid Fernet key.") from exc
def encrypt_secret(value: str) -> str:
    if not value:
        raise ValueError("Secret cannot be empty.")
    return _fernet().encrypt(value.encode("utf-8")).decode("ascii")
def decrypt_secret(token: str) -> str:
    try:
        return _fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise ValueError("Secret could not be decrypted; check the vault key.") from exc
