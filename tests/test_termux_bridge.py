"""VAX <-> Termux bridge: pairing, whitelist, queue, claim."""
from uuid import uuid4

from fastapi.testclient import TestClient

from vax_api.config import settings
from vax_api.db import initialize_database
from vax_api.main import app
from vax_api.services.termux_bridge import validate_command

settings.auth_secret = "test-secret-for-termux-bridge-0123456789"
if not settings.vault_encryption_key:
    from cryptography.fernet import Fernet
    settings.vault_encryption_key = Fernet.generate_key().decode()
initialize_database()
client = TestClient(app)


def _register():
    res = client.post("/v1/auth/register", json={
        "email": f"{uuid4().hex}@example.com",
        "password": "Qamar-Sahara-1234!z"})
    assert res.status_code in (200, 201), res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _chat(headers, text):
    res = client.post("/v1/chat", headers=headers,
                      json={"messages": [{"role": "user", "content": text}]})
    assert res.status_code == 200, res.text
    return res.json()["reply"]


def test_validate_whitelist_and_injection():
    assert validate_command("whoami") == ""
    assert validate_command("sabdns", "example.com") == ""
    assert validate_command("rm", "-rf") != ""
    assert validate_command("sabdns", "example.com;id") != ""
    assert validate_command("whoami", "x") != ""


def test_pair_queue_result_and_claim():
    owner, other = _register(), _register()
    assert "مش مربوط" in _chat(owner, "حالة ترمكس")
    code = client.post("/v1/termux/pairing-code",
                       headers=owner).json()["code"]
    paired = client.post("/v1/termux/pair", json={"code": code})
    assert paired.status_code == 200, paired.text
    token = paired.json()["device_token"]
    claim = paired.json()["claim_code"]
    # code is single-use
    assert client.post("/v1/termux/pair",
                       json={"code": code}).status_code == 400
    status = client.get("/v1/termux/status", headers=owner).json()
    assert status["linked"] and status["online"]
    # arbitrary command rejected, whitelisted queued
    bad = client.post("/v1/termux/command", headers=owner,
                      json={"command": "rm", "arg": "-rf"}).json()
    assert not bad["ok"]
    reply = _chat(owner, "شغل في ترمكس whoami")
    assert "بعت" in reply
    poll = client.post("/v1/termux/poll",
                       json={"device_token": token}).json()
    assert poll["command"]["command"] == "whoami"
    cid = poll["command"]["id"]
    assert client.post("/v1/termux/result", json={
        "device_token": token, "command_id": cid,
        "result": "u0_a129"}).status_code == 200
    latest = client.get("/v1/termux/commands/latest",
                        headers=owner).json()
    assert latest["status"] == "done" and latest["result"] == "u0_a129"
    # other user cannot see/queue on owner's device
    assert not client.get("/v1/termux/status",
                          headers=other).json()["linked"]
    # claim transfers ownership to Sabir's chat account
    assert "مربوط بحسابك" in _chat(other, f"استلم ترمكس {claim}")
    assert client.get("/v1/termux/status",
                      headers=other).json()["linked"]
    assert "Termux متصل" in _chat(other, "حالة ترمكس")
