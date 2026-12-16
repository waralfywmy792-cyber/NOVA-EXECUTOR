"""Password hashing, signed access tokens, and revocation fingerprints."""
import base64
import hashlib
import hmac
import json
import secrets
import time
from datetime import datetime, timezone
from fastapi import HTTPException, status
from nova_api.config import settings

def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1)
    return "scrypt$" + _b64(salt) + "$" + _b64(digest)

def verify_password(password: str, stored: str) -> bool:
    try:
        algorithm, salt_text, digest_text = stored.split("$", 2)
        if algorithm != "scrypt":
            return False
        actual = hashlib.scrypt(password.encode("utf-8"), salt=_unb64(salt_text), n=2**14, r=8, p=1)
        return hmac.compare_digest(actual, _unb64(digest_text))
    except (ValueError, TypeError):
        return False

def _b64(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")

def _unb64(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))

def _secret() -> bytes:
    if not settings.auth_secret or len(settings.auth_secret) < 32:
        raise HTTPException(status_code=503, detail="Authentication is not configured: set a random NOVA_AUTH_SECRET of at least 32 characters.")
    return settings.auth_secret.encode("utf-8")

def create_access_token_with_jti(user_id: str, token_version: int = 0) -> tuple[str, str, int, int]:
    now = int(time.time())
    jti = secrets.token_hex(16)
    exp = now + settings.auth_token_minutes * 60
    header = _b64(json.dumps({"alg":"HS256","typ":"JWT"}, separators=(",",":")).encode())
    payload = _b64(json.dumps({"sub":user_id,"jti":jti,"ver":token_version,"iat":now,"exp":exp}, separators=(",",":")).encode())
    unsigned = header + "." + payload
    signature = _b64(hmac.new(_secret(), unsigned.encode(), hashlib.sha256).digest())
    return unsigned + "." + signature, jti, now, exp


def create_access_token(user_id: str, token_version: int = 0) -> str:
    return create_access_token_with_jti(user_id, token_version)[0]

def read_access_token_claims(token: str) -> dict:
    try:
        header, payload, signature = token.split(".")
        unsigned = header + "." + payload
        expected = _b64(hmac.new(_secret(), unsigned.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(signature, expected):
            raise ValueError("signature")
        claims = json.loads(_unb64(payload))
        if int(claims["exp"]) <= int(time.time()) or not claims.get("sub"):
            raise ValueError("expired")
        return claims
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired access token.") from exc

def access_token_expiry(token: str) -> datetime:
    try:
        payload = token.split(".")[1]
        claims = json.loads(_unb64(payload))
        return datetime.fromtimestamp(int(claims["exp"]), tz=timezone.utc)
    except Exception as exc:
        raise HTTPException(status_code=401, detail="Invalid access token.") from exc

def access_token_fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def read_access_token(token: str) -> str:
    return str(read_access_token_claims(token)["sub"])
