"""Stealth tests: training-lab data only, values must never leak back."""
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from nova_api.config import settings
from nova_api.db import initialize_database
from nova_api.main import app
from nova_api.services import stealth as svc

settings.auth_secret = "test-only-secret-that-is-long-enough-123456"
initialize_database()
client = TestClient(app)

TRAINING_DATA = {
    "api_key": "sk-demoTRAINING_DATAkey1234567890abcd",
    "email": "demo.user@example.com",
    "card": "4242 4242 4242 4242",
    "phone": "+20 100 123 4567",
    "password": "demo-pass-1234",
}


def _headers():
    response = client.post("/v1/auth/register", json={
        "email": f"{uuid4().hex}@example.com",
        "password": "NOVA-test-password-2026!",
    })
    assert response.status_code == 201
    return {"Authorization": "Bearer " + response.json()["access_token"]}


def test_redacts_english_secrets():
    text = (f"key {TRAINING_DATA['api_key']} mail {TRAINING_DATA['email']} "
            f"card {TRAINING_DATA['card']} password: {TRAINING_DATA['password']}")
    result = svc.redact(text)
    for value in TRAINING_DATA.values():
        assert value not in result.text
    cats = {f.category for f in result.findings}
    assert {"api_key", "email", "card", "password"} <= cats


def test_redacts_arabic_labels():
    text = "كلمة السر: سرية-تدريبية-123 والبريد demo@example.com"
    result = svc.redact(text)
    assert "سرية-تدريبية-123" not in result.text
    assert "demo@example.com" not in result.text
    assert "كلمة سر" in svc.stealth_report(text)["summary_ar"]


def test_ordinary_numbers_survive():
    text = "عندي 3 كتب وسنة 2026 وطلب رقم 12345"
    assert svc.redact(text).text == text


def test_bad_card_number_not_masked():
    text = "رقم مرجعي 4242 4242 4242 4243"
    assert all(f.category != "card" for f in svc.scan(text))


def test_fingerprint_verify_without_value():
    fp = svc.fingerprint(TRAINING_DATA["api_key"])
    assert TRAINING_DATA["api_key"] not in fp
    assert svc.verify_fingerprint(TRAINING_DATA["api_key"], fp)
    assert not svc.verify_fingerprint("wrong-demo-value", fp)


def test_policy_validation_and_custom_terms():
    policy = svc.validate_policy({"custom_terms": ["مشروع سري تدريبي"]})
    result = svc.redact("ده مشروع سري تدريبي للتجربة", policy)
    assert "مشروع سري تدريبي" not in result.text
    with pytest.raises(svc.StealthPolicyError):
        svc.validate_policy({"mask_style": "rainbow"})
    with pytest.raises(svc.StealthPolicyError):
        svc.validate_policy({"categories": {"nope": True}})


def test_disabled_category_and_full_mask():
    policy = svc.validate_policy({
        "categories": {"email": False}, "mask_style": "full"})
    result = svc.redact(f"mail {TRAINING_DATA['email']} key {TRAINING_DATA['api_key']}",
                        policy)
    assert TRAINING_DATA["email"] in result.text
    assert "[api_key:hidden]" in result.text


def test_redact_mapping_hides_secret_keys():
    data = {"user": "demo", "api_key": TRAINING_DATA["api_key"],
            "nested": {"note": f"mail {TRAINING_DATA['email']}"}}
    cleaned = svc.redact_mapping(data)
    assert cleaned["api_key"] == "[hidden]"
    assert TRAINING_DATA["email"] not in str(cleaned)


def test_endpoints_require_auth_and_never_leak():
    assert client.post("/v1/stealth/redact",
                       json={"text": "x"}).status_code == 401
    headers = _headers()
    response = client.post("/v1/stealth/redact", headers=headers, json={
        "text": f"key {TRAINING_DATA['api_key']} mail {TRAINING_DATA['email']}"})
    assert response.status_code == 200
    assert TRAINING_DATA["api_key"] not in response.text
    assert TRAINING_DATA["email"] not in response.text
    assert response.json()["counts"]["api_key"] == 1


def test_policy_is_per_user():
    first, second = _headers(), _headers()
    client.put("/v1/stealth/policy", headers=first,
               json={"policy": {"custom_terms": ["كلمة تدريبية خاصة"]}})
    mine = client.get("/v1/stealth/policy", headers=first).json()
    theirs = client.get("/v1/stealth/policy", headers=second).json()
    assert mine["policy"]["custom_terms"] == ["كلمة تدريبية خاصة"]
    assert theirs["policy"]["custom_terms"] == []
