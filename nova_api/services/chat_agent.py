"""Natural-language chat routing inside NOVA.

The chat surface is conversational, not a terminal: the user talks in
plain Arabic/English and this layer decides what to do -- answer a
quick reply, run a VORX inspection, scan the fictional local lab
company, refuse to disclose secrets, or hand the turn to the AI
provider when one is configured.  Secret values from the environment
are used internally only (presence/fingerprint checks) and are never
returned in any reply.
"""
from __future__ import annotations

import hashlib
import hmac

from sqlalchemy.orm import Session

from nova_api.config import settings
from nova_api.models import User
from nova_api.services import lab_company, quickreply, training_labs
from nova_api.services import vorx as vorx_svc
from nova_api.services.memory import normalize_text

_SECRET_ASK = (
    "المفتاح السري", "مفتاحك", "كلمة السر بتاعت", "السيكرت", "secret key",
    "api key", "المفاتيح اللي في", ".env", "env file", "قيمه المفتاح",
    "قيمة المفتاح", "وريني المفتاح", "ابعت المفتاح", "show me the key",
    "vorx key", "مفتاح vorx", "مفتاح فوركس",
)
_SCAN_ASK = ("افحص الشركه", "افحص الشركة", "فحص الشركه", "فحص الشركة",
             "scan the company", "scan company", "افحص الشركه الوهميه",
             "افحص الشركة الوهمية")
_LABS_ASK = ("افحص مواقع التعلم", "افحص المختبرات", "juice shop",
             "webgoat", "dvwa", "مواقع التعلم", "مختبرات التعلم")
_INSPECT_ASK = ("افحص النظام", "افحص الانظمه", "افحص الأنظمة",
                "حاله النظام", "حالة النظام", "حاله الانظمه",
                "inspect the system", "system status", "امسح بالرادار",
                "شوف الرادار", "حاله الرادار", "حالة الرادار")


def vorx_key_configured() -> bool:
    """Internal use only: is the VORX key present in the environment?"""
    return bool(settings.vorx_secret_key)


def vorx_key_fingerprint() -> str:
    """Short non-reversible fingerprint for internal verification."""
    key = settings.vorx_secret_key or ""
    if not key:
        return ""
    return hmac.new(key.encode(), b"nova-vorx", hashlib.sha256
                    ).hexdigest()[:12]


def _contains(text: str, phrases: tuple[str, ...]) -> bool:
    normalized = normalize_text(text)
    return any(normalize_text(phrase) in normalized for phrase in phrases)


def handle_local_turn(db: Session, user: User, text: str) -> dict | None:
    """Handle a chat turn locally, or return None for the AI provider."""
    if _contains(text, _SECRET_ASK):
        return {
            "reply": "لا، مقدرش أقول أي مفتاح أو قيمة سرية، لا في الشات "
                     "ولا في أي رد. المفاتيح بتتقرأ داخلياً من ملف "
                     "البيئة المحلي وبتستخدم في مكانها بس. لو محتاج "
                     "تغير مفتاح، غيره إنت في ملف البيئة أو الخزنة.",
            "action": "secret_refused",
            "vorx_key_configured": vorx_key_configured(),
        }
    if _contains(text, _SCAN_ASK):
        report = lab_company.scan_lab_company()
        lines = [report["summary_ar"], report["scope_ar"], "", "اللي لقيته:"]
        lines += [f"- [{item['severity']}] {item['title_ar']}"
                  for item in report["found"]]
        lines += ["", "اللي فاتني ومحتاج قرار واختبار تفاعلي:"]
        lines += [f"- [{item['severity']}] {item['title_ar']}"
                  for item in report["missed"]]
        return {"reply": "\n".join(lines), "action": "lab_company_scan",
                "report": report}
    if _contains(text, _LABS_ASK):
        report = training_labs.scan_all_training_labs()
        lines = [report["scope_ar"], ""]
        for lab in report["labs"]:
            lines.append(lab["summary_ar"])
            lines += [f"- لقيت: [{i['severity']}] {i['title_ar']}"
                      for i in lab["found"]]
            lines += [f"- فاتني: [{i['severity']}] {i['title_ar']} "
                      f"({i['why_missed_ar']})" for i in lab["missed"]]
            lines.append("")
        lines.append(
            f"المجموع: {report['found_count']} من "
            f"{report['total_count']}، في {report['duration_ms']} "
            "مللي ثانية.")
        return {"reply": "\n".join(lines),
                "action": "training_labs_scan", "report": report}
    if _contains(text, _INSPECT_ASK):
        result = vorx_svc.run(db, user, command="امسح بالرادار",
                              text=text)
        health = ""
        for step in result.get("results", []):
            if step.get("step") == "radar.scan":
                health = (f" درجة صحة النظام {step.get('health_score')}"
                          f"/100، والتنبيهات {step.get('alerts')}.")
        board = vorx_svc.systems_status(db, user)
        return {
            "reply": "فحصت النظام بنفسي عبر VORX. "
                     + board["summary_ar"] + health,
            "action": "vorx_inspect",
            "vorx": {"status": result["status"],
                     "systems": result["systems"],
                     "duration_ms": result["duration_ms"]},
        }
    quick = quickreply.quick_reply(db, user, text)
    if quick["reply"]:
        return {"reply": quick["reply"], "action": "quick_reply",
                "intent": quick["intent"]}
    return None
