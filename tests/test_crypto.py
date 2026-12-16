"""Encryption tests: training-lab data only, tamper and isolation verified."""
import base64
from uuid import uuid4

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from nova_api.config import settings
from nova_api.db import initialize_database
from nova_api.main import app

settings.auth_secret = "test-only-secret-that-is-long-enough-123456"
settings.vault_encryption_key = Fernet.generate_key().decode()
initialize_database()
client = TestClient(app)

TRAINING_TEXT = "رسالة تدريبية للتجربة فقط 12345"


def _headers():
    response = client.post("/v1/auth/register", json={
        "email": f"{uuid4().hex}@example.com",
        "password": "NOVA-test-password-2026!",
    })
    assert response.status_code == 201
    return {"Authorization": "Bearer " + response.json()["access_token"]}


def _key(headers, label="default"):
    response = client.post("/v1/crypto/keys", json={"label": label},
                           headers=headers)
    assert response.status_code == 201
    return response.json()


def test_encrypt_decrypt_roundtrip_and_no_leaks():
    headers = _headers()
    key = _key(headers)
    assert "wrapped" not in str(key) and key["status"] == "active"
    encrypted = client.post("/v1/crypto/encrypt",
                            json={"text": TRAINING_TEXT}, headers=headers)
    assert encrypted.status_code == 200
    envelope = encrypted.json()
    assert TRAINING_TEXT not in encrypted.text
    assert envelope["algorithm"] == "AES-256-GCM"
    decrypted = client.post("/v1/crypto/decrypt",
                            json={"envelope": envelope}, headers=headers)
    assert decrypted.status_code == 200
    assert decrypted.json()["text"] == TRAINING_TEXT
    verified = client.post("/v1/crypto/verify",
                           json={"envelope": envelope}, headers=headers)
    assert verified.json()["valid"] is True


def test_tampered_ciphertext_is_refused():
    headers = _headers()
    _key(headers)
    envelope = client.post("/v1/crypto/encrypt",
                           json={"text": TRAINING_TEXT},
                           headers=headers).json()
    raw = bytearray(base64.b64decode(envelope["ciphertext"]))
    raw[0] ^= 0xFF
    envelope["ciphertext"] = base64.b64encode(bytes(raw)).decode()
    refused = client.post("/v1/crypto/decrypt",
                          json={"envelope": envelope}, headers=headers)
    assert refused.status_code == 422
    assert TRAINING_TEXT not in refused.text


def test_rotation_retires_old_and_revoke_refuses():
    headers = _headers()
    key = _key(headers)
    envelope = client.post("/v1/crypto/encrypt",
                           json={"text": TRAINING_TEXT},
                           headers=headers).json()
    rotated = client.post(f"/v1/crypto/keys/{key['id']}/rotate",
                          headers=headers)
    assert rotated.status_code == 200
    assert rotated.json()["previous"]["status"] == "retired"
    assert rotated.json()["current"]["version"] == 2
    # Old envelope still decrypts with the retired key.
    decrypted = client.post("/v1/crypto/decrypt",
                            json={"envelope": envelope}, headers=headers)
    assert decrypted.json()["text"] == TRAINING_TEXT
    # Revoking the retired key refuses further decryption.
    revoked = client.post(f"/v1/crypto/keys/{key['id']}/revoke",
                          headers=headers)
    assert revoked.json()["status"] == "revoked"
    refused = client.post("/v1/crypto/decrypt",
                          json={"envelope": envelope}, headers=headers)
    assert refused.status_code == 422


def test_other_user_cannot_use_key_or_envelope():
    owner = _headers()
    _key(owner)
    envelope = client.post("/v1/crypto/encrypt",
                           json={"text": TRAINING_TEXT},
                           headers=owner).json()
    stranger = _headers()
    refused = client.post("/v1/crypto/decrypt",
                          json={"envelope": envelope}, headers=stranger)
    assert refused.status_code == 422
    assert client.get("/v1/crypto/keys",
                      headers=stranger).json()["keys"] == []


def test_file_roundtrip_and_size_limit():
    headers = _headers()
    _key(headers)
    content = base64.b64encode("ملف تدريبي".encode()).decode()
    envelope = client.post("/v1/crypto/encrypt-file", json={
        "content_base64": content, "filename": "demo.txt"},
        headers=headers)
    assert envelope.status_code == 200
    back = client.post("/v1/crypto/decrypt-file",
                       json={"envelope": envelope.json()}, headers=headers)
    assert back.json()["content_base64"] == content
    too_big = base64.b64encode(b"x" * (512 * 1024 + 1)).decode()
    refused = client.post("/v1/crypto/encrypt-file",
                          json={"content_base64": too_big},
                          headers=headers)
    assert refused.status_code == 422


def test_stealth_scan_and_redact_first():
    headers = _headers()
    _key(headers)
    text = "بريد تدريبي demo@example.com وكلمة السر: demo1234"
    envelope = client.post("/v1/crypto/encrypt", json={
        "text": text, "redact_first": True}, headers=headers).json()
    assert envelope["stealth"]["total"] >= 2
    assert envelope["stealth"]["redacted_first"] is True
    decrypted = client.post("/v1/crypto/decrypt",
                            json={"envelope": envelope},
                            headers=headers).json()
    assert "demo@example.com" not in decrypted["text"]
    assert "demo1234" not in decrypted["text"]


def test_encrypt_without_key_is_refused_and_status():
    headers = _headers()
    refused = client.post("/v1/crypto/encrypt",
                          json={"text": TRAINING_TEXT}, headers=headers)
    assert refused.status_code == 422
    status = client.get("/v1/crypto/status", headers=headers).json()
    assert status["algorithm"] == "AES-256-GCM"
    assert status["vault_master_key_configured"] is True
    assert status["keys"]["active"] == 0
