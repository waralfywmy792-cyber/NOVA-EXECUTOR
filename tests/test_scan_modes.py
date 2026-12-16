"""Scan-mode separation: training lab versus real company permission."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient

from vax_api.config import settings
from vax_api.db import initialize_database
from vax_api.main import app
from vax_api.services.lab_company import scan_lab_company
from vax_api.services.training_labs import scan_all_training_labs

settings.auth_secret = "test-only-secret-that-is-long-enough-123456"
initialize_database()
client = TestClient(app)
ROOT = Path(__file__).resolve().parent.parent
TRAINING_BANNER = "ده فحص تدريب، في مختبر تدريب، مش فحص حقيقي."


def _headers():
    response = client.post("/v1/auth/register", json={
        "email": f"{uuid4().hex}@example.com",
        "password": "VAX-test-password-2026!",
    })
    assert response.status_code == 201
    return {"Authorization": "Bearer " + response.json()["access_token"]}


def _chat(headers, message):
    return client.post("/v1/chat", json={
        "messages": [{"role": "user", "content": message}],
    }, headers=headers)


def test_banned_wording_is_absent_from_project_files():
    # Build the checked terms from code points so this test file itself
    # does not reintroduce the wording it proves absent.
    arabic = "".join(map(chr, [1608, 1607, 1605, 1610]))
    english = ["".join(map(chr, codes)) for codes in (
        [102, 97, 107, 101],
        [100, 117, 109, 109, 121],
        [102, 105, 99, 116, 105, 111, 110, 97, 108],
    )]
    terms = [arabic, *english]
    offenders = []
    for path in ROOT.rglob("*"):
        if not path.is_file():
            continue
        if ".git" in path.parts or path.name == ".env":
            continue
        if "__pycache__" in path.parts or ".pytest_cache" in path.parts:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        lowered = text.casefold()
        if any(term in lowered for term in terms):
            offenders.append(str(path.relative_to(ROOT)))
    assert offenders == []


def test_training_reports_state_training_mode_clearly():
    company = scan_lab_company()
    assert company["mode"] == "training"
    assert company["is_real_scan"] is False
    assert company["banner_ar"] == TRAINING_BANNER
    assert TRAINING_BANNER in company["summary_ar"]

    labs = scan_all_training_labs()
    assert labs["mode"] == "training"
    assert labs["is_real_scan"] is False
    assert labs["banner_ar"] == TRAINING_BANNER
    assert all(lab["banner_ar"] == TRAINING_BANNER for lab in labs["labs"])


def test_chat_training_company_is_labelled_training():
    response = _chat(_headers(), "افحص شركة مختبر التدريب وقولي لقيت إيه")
    assert response.status_code == 200, response.text
    reply = response.json()["reply"]
    assert reply.startswith(TRAINING_BANNER)
    assert "12 من 16" in reply


def test_chat_real_company_without_written_permission_is_refused():
    response = _chat(_headers(), "افحص شركة")
    assert response.status_code == 200, response.text
    reply = response.json()["reply"]
    assert "لا! هات إذن مكتوب الأول" in reply
    assert "12 من 16" not in reply
    assert "فحصت" not in reply


def test_real_gate_requires_registered_active_written_permission():
    headers = _headers()
    refused = client.post("/v1/scan-modes/real/gate", json={
        "target": "company.example",
    }, headers=headers)
    assert refused.status_code == 403
    assert "هات إذن مكتوب الأول" in refused.text

    now = datetime.now(timezone.utc)
    created = client.post("/v1/scan-authorizations", json={
        "company_name": "شركة تدريب مسجلة للإذن",
        "target": "https://company.example",
        "written_permission_reference": "PERMISSION-2026-001",
        "scope": "فحص سلبي للصفحات العامة فقط",
        "valid_from": (now - timedelta(hours=1)).isoformat(),
        "valid_until": (now + timedelta(days=1)).isoformat(),
    }, headers=headers)
    assert created.status_code == 201, created.text
    assert created.json()["target"] == "company.example"

    allowed = client.post("/v1/scan-modes/real/gate", json={
        "target": "company.example",
    }, headers=headers)
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["mode"] == "real"
    assert allowed.json()["allowed"] is True
    assert allowed.json()["scan_performed"] is False
    assert "لسه مفيش فحص اتنفذ" in allowed.json()["reply_ar"]

    chat = _chat(headers, "افحص شركة company.example")
    assert chat.status_code == 200, chat.text
    # Permission is registered, so the chat attempts the passive scan;
    # the reserved .example host cannot resolve, so it says so honestly
    # instead of claiming a scan happened.
    assert "الإذن المكتوب مسجل وساري" in chat.json()["reply"]
    assert "متعملش" in chat.json()["reply"]

    revoked = client.delete(
        f"/v1/scan-authorizations/{created.json()['id']}", headers=headers)
    assert revoked.status_code == 200
    refused_again = client.post("/v1/scan-modes/real/gate", json={
        "target": "company.example",
    }, headers=headers)
    assert refused_again.status_code == 403


def test_scan_modes_endpoint_separates_training_and_real():
    response = client.get("/v1/scan-modes", headers=_headers())
    assert response.status_code == 200
    modes = response.json()["modes"]
    assert modes["training"]["banner_ar"] == TRAINING_BANNER
    assert modes["training"]["is_real_scan"] is False
    assert modes["real"]["requires_written_permission"] is True


def test_real_mode_is_default_and_homepage_is_chat_first():
    modes = client.get("/v1/scan-modes", headers=_headers()).json()["modes"]
    assert modes["default_mode"] == "real"
    assert modes["real"]["is_default"] is True
    assert modes["training"]["is_default"] is False
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    # One chat screen: logo, messages, white composer and send button.
    assert "<title>VAX — كلّمه، يردّ، ويفحص من الشات</title>" in html
    assert 'id="chat-form"' in html
    assert 'id="chat-input"' in html
    assert "ابعت" in html
    assert "/web/icon.svg" in html
    # No sidebar, no system tabs, no separate scan interface.
    assert "sidebar" not in html
    assert "Command Center" not in html
    assert 'id="real-scan-form"' not in html
    assert "workspace-panel" not in html
    css = (ROOT / "web" / "app.css").read_text(encoding="utf-8")
    assert "100dvh" in css
    assert "background: #fff" in css
    js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
    assert "/v1/chat" in js
    assert "VaxWorkspace" not in js


def test_chat_training_lab_and_capabilities_and_site_refusal():
    headers = _headers()
    lab = _chat(headers, "افحص مختبر تدريب")
    assert lab.status_code == 200, lab.text
    assert lab.json()["reply"].startswith(TRAINING_BANNER)
    assert "12 من 16" in lab.json()["reply"]
    assert "24 من 35" in lab.json()["reply"]

    caps = _chat(headers, "ايه الحاجات اللي بتقدر تعملها دلوقتي؟")
    assert caps.status_code == 200, caps.text
    assert "الفحص من" in caps.json()["reply"]
    assert "افحص النظام" in caps.json()["reply"]

    refused = _chat(headers, "افحص example.com")
    assert refused.status_code == 200, refused.text
    assert "لا! هات إذن مكتوب الأول" in refused.json()["reply"]
    assert "سجل إذن مكتوب لفحص example.com" in refused.json()["reply"]


def test_chat_registers_written_permission_then_attempts_scan():
    headers = _headers()
    response = _chat(
        headers, "سجل إذن مكتوب لفحص company.example مرجع PERM-2026-777")
    assert response.status_code == 200, response.text
    reply = response.json()["reply"]
    # Registered, then the passive scan is attempted from chat; the
    # reserved host cannot resolve, so the reply is honest about it.
    assert "سجلت الإذن المكتوب" in reply or "الإذن المكتوب مسجل" in reply
    assert "متعملش" in reply
    listed = client.get("/v1/scan-authorizations", headers=headers)
    targets = [item["target"] for item in listed.json()["authorizations"]]
    assert "company.example" in targets


def test_real_passive_scan_requires_permission_then_scans_headers():
    import httpx
    from vax_api.db import SessionLocal
    from vax_api.models import User
    from vax_api.services import scan_modes as svc
    from sqlalchemy import select

    headers = _headers()
    refused = client.post("/v1/scan-modes/real/scan", json={
        "target": "company.example",
    }, headers=headers)
    assert refused.status_code == 403
    assert "هات إذن مكتوب الأول" in refused.text

    now = datetime.now(timezone.utc)
    created = client.post("/v1/scan-authorizations", json={
        "company_name": "شركة مسجلة للإذن",
        "target": "company.example",
        "written_permission_reference": "PERMISSION-2026-002",
        "scope": "فحص سلبي للهيدرز فقط",
        "valid_from": (now - timedelta(hours=1)).isoformat(),
        "valid_until": (now + timedelta(days=1)).isoformat(),
    }, headers=headers)
    assert created.status_code == 201, created.text

    def handler(request):
        return httpx.Response(200, headers={
            "content-type": "text/html",
            "set-cookie": "session=abc; Path=/",
            "server": "ExampleServer",
        }, text="<html></html>")

    with SessionLocal() as db:
        user = db.scalars(select(User).order_by(
            User.created_at.desc())).first()
        result = svc.real_passive_scan(
            db, user, "company.example",
            transport=httpx.MockTransport(handler),
            resolver=lambda host: ["93.184.216.34"],
            allowlist=["company.example"],
        )
    assert result["mode"] == "real"
    assert result["scan_performed"] is True
    assert result["is_real_scan"] is True
    ids = {item["id"] for item in result["findings"]}
    assert "missing-hsts" in ids
    assert "missing-csp" in ids
    assert "cookie-without-secure" in ids
