"""All systems from chat + image understanding."""
import base64

import pytest
from fastapi.testclient import TestClient

from vax_api.config import settings
from vax_api.db import initialize_database
from vax_api.main import app
from vax_api.services import chat_systems, vision

settings.auth_secret = "test-auth-secret-for-chat-systems"
if not settings.vault_encryption_key:
    from cryptography.fernet import Fernet
    settings.vault_encryption_key = Fernet.generate_key().decode()
initialize_database()
client = TestClient(app)


def _register(client, email=None):
    from uuid import uuid4
    res = client.post("/v1/auth/register", json={
        "email": f"{uuid4().hex}@example.com",
        "password": "Qamar-Sahara-1234!z"})
    assert res.status_code in (200, 201), res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _chat(client, headers, text):
    res = client.post("/v1/chat", headers=headers,
                      json={"messages": [{"role": "user", "content": text}]})
    assert res.status_code == 200, res.text
    return res.json()["reply"]


@pytest.mark.parametrize("command,marker", [
    ("حالة الأنظمة", "الرادار"),
    ("شغل الرادار", "الرادار مسح"),
    ("الخصوصية", "التخفي"),
    ("حالة التشفير", "التشفير"),
    ("حالة الخزنة", "الخزنة"),
    ("عرض الكود", "عرض الكود"),
    ("حالة التجربة", "التجربة"),
    ("ذاكرتك", "ذكريات"),
    ("الأدوات", "أداة"),
    ("مهامي", "مهام"),
    ("إشعاراتي", "إشعارات"),
])
def test_every_system_answers_from_chat(command, marker):
    headers = _register(client, f"s-{abs(hash(command))}@example.com")
    assert marker in _chat(client, headers, command)


def test_stealth_redact_and_memory_and_crypto_round_trip():
    headers = _register(client, "roundtrip@example.com")
    reply = _chat(client, headers,
                  "اخفي البيانات من: إيميلي secret@example.com")
    assert "secret@example.com" not in reply
    assert "حفظتها" in _chat(client, headers, "افتكر إن لوني المفضل أزرق")
    assert "أزرق" in _chat(client, headers, "دور في ذاكرتك عن لوني")
    assert "اتشفر" in _chat(client, headers, "شفر النص ده: كلمة سر المشروع")
    assert "كلمة سر المشروع" in _chat(client, headers, "فك تشفير آخر نص")


def test_general_question_is_not_a_system_command():
    assert chat_systems.handle_system_turn(
        None, None, "اشرح لي يعني إيه ذكاء اصطناعي؟") is None
    assert chat_systems.handle_system_turn(
        None, None, "إيه الفرق بين التشفير والتخفي في العموم؟") is None


def test_decode_image_validates_magic_and_size():
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    data, mime = vision.decode_image(base64.b64encode(png).decode())
    assert mime == "image/png" and data == png
    with pytest.raises(vision.ImageError):
        vision.decode_image(base64.b64encode(b"not an image").decode())
    with pytest.raises(vision.ImageError):
        vision.decode_image("!!!not-base64!!!")


def test_provider_errors_are_friendly_arabic():
    from vax_api.services.llm import provider_error_for_status
    message = str(provider_error_for_status(400))
    assert "معلش" in message and "HTTP" not in message


def test_image_endpoint_describes_and_stores_text_only(monkeypatch):
    async def stub_describe(data, mime, question="", api_key=None):
        assert mime == "image/png"
        return "دي صورة اختبار زرقا مكتوب عليها VAX."

    monkeypatch.setattr(vision, "describe_image", stub_describe)
    headers = _register(client, "vision@example.com")
    png = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32).decode()
    res = client.post("/v1/chat/image", headers=headers, json={
        "image_base64": png, "question": "إيه اللي في الصورة؟"})
    assert res.status_code == 200, res.text
    assert "VAX" in res.json()["reply"]
    bad = client.post("/v1/chat/image", headers=headers, json={
        "image_base64": base64.b64encode(b"junk junk junk").decode()})
    assert bad.status_code == 422
