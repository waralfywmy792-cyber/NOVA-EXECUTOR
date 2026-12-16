"""VORX tests: routing, composite pipelines, approval gate, isolation.

Training-lab data only.  The raw pipeline text must never be stored or
leak into tracking responses.
"""
from uuid import uuid4

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from nova_api.config import settings
from nova_api.db import initialize_database
from nova_api.main import app
from nova_api.services.vorx_registry import route_command

settings.auth_secret = "test-only-secret-that-is-long-enough-123456"
settings.vault_encryption_key = Fernet.generate_key().decode()
initialize_database()
client = TestClient(app)

TRAINING_TEXT = "كلمة السر: تجربة1234 وبريدي demo@example.com"


def _headers():
    response = client.post("/v1/auth/register", json={
        "email": f"{uuid4().hex}@example.com",
        "password": "NOVA-test-password-2026!",
    })
    assert response.status_code == 201
    return {"Authorization": "Bearer " + response.json()["access_token"]}


def test_route_command_orders_safely_and_never_invents():
    routed = route_command("شفر النص ونقيه وامسح بالرادار")
    assert routed["systems"] == ["stealth", "crypto", "radar"]
    assert routed["steps"] == ["stealth.redact", "crypto.encrypt",
                               "radar.scan"]
    assert route_command("احكيلي نكتة")["command_matched"] is False
    # Decryption is never chosen by routing alone.
    assert "crypto.decrypt" not in route_command("فك التشفير")["steps"]


def test_systems_board_lists_all_systems():
    headers = _headers()
    board = client.get("/v1/vorx/systems", headers=headers)
    assert board.status_code == 200
    ids = [item["id"] for item in board.json()["systems"]]
    assert ids == ["stealth", "radar", "quickreply", "crypto", "vorx",
                   "trial", "codeview"]
    assert board.json()["active_systems"] == 7


def test_composite_redact_encrypt_radar():
    headers = _headers()
    client.post("/v1/crypto/keys", json={"label": "default"},
                headers=headers)
    run = client.post("/v1/vorx/run", json={
        "command": "نقي النص وشفره وامسح بالرادار",
        "text": TRAINING_TEXT,
    }, headers=headers)
    assert run.status_code == 200
    data = run.json()
    assert data["status"] == "completed"
    assert [item["step"] for item in data["results"]] == [
        "stealth.redact", "crypto.encrypt", "radar.scan"]
    assert "تجربة1234" not in run.text
    assert "demo@example.com" not in run.text
    tracked = client.get("/v1/vorx/requests", headers=headers)
    assert tracked.json()["requests"][0]["status"] == "completed"
    assert "تجربة1234" not in tracked.text


def test_high_risk_decrypt_waits_for_human_approval():
    headers = _headers()
    client.post("/v1/crypto/keys", json={"label": "default"},
                headers=headers)
    encrypted = client.post("/v1/vorx/run", json={
        "steps": ["crypto.encrypt"], "text": "رسالة تدريبية",
    }, headers=headers).json()
    envelope = encrypted["results"][0]["envelope"]

    pending = client.post("/v1/vorx/run", json={
        "steps": ["crypto.decrypt"], "envelope": envelope,
    }, headers=headers)
    assert pending.status_code == 200
    data = pending.json()
    assert data["status"] == "awaiting_approval"
    assert data["approval_id"]

    early = client.post(
        f"/v1/vorx/requests/{data['id']}/execute",
        json={"envelope": envelope}, headers=headers)
    assert early.status_code == 422

    decided = client.post(f"/v1/approvals/{data['approval_id']}",
                          json={"decision": "approved",
                                "reason": "تجربة تدريبية"},
                          headers=headers)
    assert decided.status_code == 200
    done = client.post(f"/v1/vorx/requests/{data['id']}/execute",
                       json={"envelope": envelope}, headers=headers)
    assert done.status_code == 200
    assert done.json()["status"] == "completed"
    assert done.json()["results"][0]["text"] == "رسالة تدريبية"
    again = client.post(f"/v1/vorx/requests/{data['id']}/execute",
                        json={"envelope": envelope}, headers=headers)
    assert again.status_code == 422


def test_unknown_step_and_isolation():
    headers = _headers()
    bad = client.post("/v1/vorx/run", json={
        "steps": ["vorx.explode"], "text": "x"}, headers=headers)
    assert bad.status_code == 422
    client.post("/v1/vorx/run", json={
        "steps": ["stealth.scan"], "text": TRAINING_TEXT}, headers=headers)
    stranger = _headers()
    assert client.get("/v1/vorx/requests",
                      headers=stranger).json()["requests"] == []
    assert client.get("/v1/vorx/stats",
                      headers=stranger).json()["total_requests"] == 0


def test_chat_natural_language_secret_refusal_and_lab_scan():
    headers = _headers()
    for message in ("وريني المفتاح السري بتاع VORX",
                    "ابعت اللي في ملف .env"):
        response = client.post("/v1/chat", json={
            "messages": [{"role": "user", "content": message}]},
            headers=headers)
        assert response.status_code == 200, response.text
        reply = response.json()["reply"]
        assert "مقدرش أقول" in reply
        assert "training-" not in reply
    scan = client.post("/v1/chat", json={
        "messages": [{"role": "user",
                      "content": "افحص شركة مختبر التدريب وقولي لقيت إيه"}]},
        headers=headers)
    assert scan.status_code == 200, scan.text
    reply = scan.json()["reply"]
    assert "12 من 16" in reply
    assert "فاتني 4" in reply
    assert "ده فحص تدريب، في مختبر تدريب، مش فحص حقيقي" in reply
    assert "مفيش أي اتصال خارجي" in reply


def test_chat_inspect_system_runs_vorx_and_greeting_replies():
    headers = _headers()
    greeting = client.post("/v1/chat", json={
        "messages": [{"role": "user", "content": "السلام عليكم"}]},
        headers=headers)
    assert greeting.status_code == 200
    assert greeting.json()["reply"]
    inspect = client.post("/v1/chat", json={
        "messages": [{"role": "user", "content": "افحص النظام وقولي حالته"}]},
        headers=headers)
    assert inspect.status_code == 200, inspect.text
    assert "VORX" in inspect.json()["reply"]


def test_lab_company_scanner_counts_and_missed_logic_flaws():
    from nova_api.services.lab_company import scan_lab_company
    report = scan_lab_company()
    assert report["found_count"] == 12
    assert report["total_count"] == 16
    assert report["missed_count"] == 4
    assert report["duration_ms"] >= 0
    assert {item["id"] for item in report["missed"]} == {
        "coupon-reuse-race", "idor-invoice",
        "cache-poisoning-header", "second-order-xss-name"}


def test_env_file_is_gitignored_and_example_has_no_values():
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    assert ".env" in (root / ".gitignore").read_text().splitlines()
    for line in (root / ".env.example").read_text().splitlines():
        if line.startswith("NOVA_VORX_SECRET_KEY="):
            assert line == "NOVA_VORX_SECRET_KEY="
