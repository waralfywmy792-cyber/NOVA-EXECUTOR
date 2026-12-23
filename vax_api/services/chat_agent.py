"""Natural-language chat routing inside VAX.

The chat surface is conversational, not a terminal: the user talks in
plain Arabic/English and this layer decides what to do -- answer a
quick reply, run a VAX inspection, scan the training-lab local lab
company, refuse to disclose secrets, or hand the turn to the AI
provider when one is configured.  Secret values from the environment
are used internally only (presence/fingerprint checks) and are never
returned in any reply.
"""
from __future__ import annotations

import hashlib
import hmac
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from vax_api.config import settings
from vax_api.models import User
from vax_api.services import chat_systems, lab_company, quickreply, scan_modes, termux_bridge, training_labs
from vax_api.services import vax as vax_svc
from vax_api.services.memory import normalize_text

_SECRET_ASK = (
    "المفتاح السري", "مفتاحك", "كلمة السر بتاعت", "السيكرت", "secret key",
    "api key", "المفاتيح اللي في", ".env", "env file", "قيمه المفتاح",
    "قيمة المفتاح", "وريني المفتاح", "ابعت المفتاح", "show me the key",
    "vax key", "مفتاح vax", "مفتاح فاكس",
)
_TRAINING_COMPANY_ASK = (
    "افحص شركة مختبر التدريب", "افحص شركه مختبر التدريب",
    "افحص الشركة التدريبية", "افحص الشركه التدريبيه",
    "فحص شركة مختبر التدريب", "scan the training lab company",
    "scan training lab company",
)
_REAL_COMPANY_ASK = (
    "افحص شركه", "افحص شركة", "افحص الشركه", "افحص الشركة",
    "فحص شركه", "فحص شركة", "فحص الشركه", "فحص الشركة",
    "scan the company", "scan company", "افحص شركة حقيقية",
    "افحص شركه حقيقيه",
)
_LABS_ASK = ("افحص مواقع التعلم", "افحص المختبرات", "juice shop",
             "webgoat", "dvwa", "مواقع التعلم", "مختبرات التعلم")
_INSPECT_ASK = ("افحص النظام", "افحص الانظمه", "افحص الأنظمة",
                "حاله النظام", "حالة النظام", "حاله الانظمه",
                "inspect the system", "system status", "امسح بالرادار",
                "شوف الرادار", "حاله الرادار", "حالة الرادار")
_TRAINING_LAB_ASK = ("افحص مختبر تدريب", "افحص مختبر التدريب",
                     "فحص مختبر تدريب", "افحص المختبر",
                     "scan the training lab", "scan training lab")
_CAPABILITY_ASK = ("بتقدر تعمل ايه", "تقدر تعمل ايه", "ايه الحاجات اللي بتقدر",
                   "الحاجات اللي بتقدر تعملها", "قدراتك ايه",
                   "what can you do")
_PERMISSION_REGISTER_ASK = ("سجل اذن مكتوب", "سجل إذن مكتوب",
                            "عندي اذن مكتوب", "عندي إذن مكتوب",
                            "معايا اذن مكتوب", "معايا إذن مكتوب")
_DOMAIN_RE = re.compile(
    r"(?:https?://)?((?:[a-z0-9-]+\.)+[a-z]{2,})(?:/[^\s]*)?",
    re.IGNORECASE)
_REFERENCE_RE = re.compile(r"(?:مرجع|reference|ref)\s*[:：]?\s*([^\s،,]+)",
                           re.IGNORECASE)


def vax_key_configured() -> bool:
    """Internal use only: is the VAX key present in the environment?"""
    return bool(settings.vax_secret_key)


def vax_key_fingerprint() -> str:
    """Short non-reversible fingerprint for internal verification."""
    key = settings.vax_secret_key or ""
    if not key:
        return ""
    return hmac.new(key.encode(), b"vax-vax", hashlib.sha256
                    ).hexdigest()[:12]


def _contains(text: str, phrases: tuple[str, ...]) -> bool:
    normalized = normalize_text(text)
    return any(normalize_text(phrase) in normalized for phrase in phrases)


def _extract_domain(text: str) -> str:
    match = _DOMAIN_RE.search(text or "")
    return match.group(1).casefold().rstrip(".") if match else ""


def _register_permission_turn(db: Session, user: User, text: str) -> dict:
    """Register a written permission from chat, then the scan can run."""
    target = _extract_domain(text)
    reference_match = _REFERENCE_RE.search(text or "")
    reference = reference_match.group(1).strip(" .") if reference_match else ""
    if not target or len(reference) < 3:
        return {
            "reply": "عشان أسجل الإذن المكتوب وأفحص، ابعتلي اسم الموقع "
                     "ومرجع الإذن كده: «سجل إذن مكتوب لفحص example.com "
                     "مرجع PERM-2026-001». من غير إذن مكتوب مسجل مش هفحص.",
            "action": "real_scan_permission_details_needed",
            "mode": "real", "scan_performed": False,
        }
    now = datetime.now(timezone.utc)
    try:
        scan_modes.register_authorization(
            db, user, company_name=target, target=target,
            written_permission_reference=reference,
            scope="فحص سلبي للصفحات العامة والهيدرز فقط من الشات",
            valid_from=now - timedelta(minutes=5),
            valid_until=now + timedelta(days=30),
        )
    except scan_modes.ScanModeError as exc:
        return {"reply": f"الإذن متسجلش: {exc}",
                "action": "real_scan_permission_register_failed",
                "mode": "real", "scan_performed": False}
    return _real_site_scan_turn(db, user, target, registered_now=True)


def _real_site_scan_turn(db: Session, user: User, target: str, *,
                         registered_now: bool = False) -> dict:
    """Run the passive real scan from chat, or refuse without permission."""
    gate = scan_modes.real_scan_gate(db, user, target)
    if not gate["allowed"]:
        return {
            "reply": gate["reply_ar"] + f" الهدف: {target}. لو معاك إذن "
                     "مكتوب من صاحبه، سجله من الشات كده: «سجل إذن مكتوب "
                     f"لفحص {target} مرجع PERM-2026-001» وبعدها هفحص على طول.",
            "action": "real_scan_refused_no_permission",
            "mode": "real", "scan_performed": False, "gate": gate,
        }
    try:
        result = scan_modes.real_passive_scan(db, user, target)
    except scan_modes.ScanModeError as exc:
        prefix = "سجلت الإذن المكتوب للهدف ده لمدة 30 يوم. " \
            if registered_now else ""
        return {
            "reply": prefix + "الإذن المكتوب مسجل وساري، بس الفحص "
                     f"الحقيقي متعملش: {exc}",
            "action": "real_scan_failed", "mode": "real",
            "scan_performed": False,
        }
    lines = []
    if registered_now:
        lines.append("سجلت الإذن المكتوب للهدف ده لمدة 30 يوم.")
    lines.append(result["summary_ar"])
    lines.append(f"حالة الرد: {result['status_code']}")
    if result["findings"]:
        lines.append("الملاحظات:")
        lines += [f"- [{item['severity']}] {item['title_ar']}: "
                  f"{item['detail_ar']}" for item in result["findings"]]
    else:
        lines.append("مفيش ملاحظات على الهيدرز اللي اتفحصت.")
    return {"reply": "\n".join(lines), "action": "real_site_scan",
            "mode": "real", "scan_performed": True,
            "is_real_scan": True, "report": result}


def _termux_turn(db: Session, user: User, text: str) -> dict | None:
    """Termux bridge commands from chat; None = not a Termux turn."""
    if "ترمكس" not in text and "termux" not in text.casefold():
        return None
    if _contains(text, ("اربط ترمكس", "ربط ترمكس", "pair termux")):
        made = termux_bridge.create_pairing(db, user)
        return {"reply": "كود ربط Termux بتاعك (صالح 15 دقيقة):\n"
                + made["code"] + "\nشغل الجسر في Termux بنفس الكود، "
                "وبعدها قول «حالة ترمكس».", "action": "termux_pairing"}
    if _contains(text, ("استلم ترمكس", "claim termux")):
        parts = text.replace("：", " ").split()
        code = parts[-1] if parts else ""
        return {"reply": termux_bridge.claim(db, user, code)["message_ar"],
                "action": "termux_claim"}
    if _contains(text, ("حالة ترمكس", "حاله ترمكس", "termux status")):
        return {"reply": termux_bridge.status(db, user)["message_ar"],
                "action": "termux_status"}
    if _contains(text, ("شغل في ترمكس", "نفذ في ترمكس", "run in termux")):
        rest = text
        for phrase in ("شغل في ترمكس", "نفذ في ترمكس", "run in termux"):
            rest = rest.replace(phrase, " ")
        parts = rest.strip(" :：").split()
        if not parts:
            return {"reply": "قول الأمر كده: «شغل في ترمكس whoami» أو "
                    "«شغل في ترمكس sabdns example.com». المسموح بس: "
                    + "، ".join(termux_bridge.WHITELIST),
                    "action": "termux_command_help"}
        queued = termux_bridge.queue(db, user, parts[0].casefold(),
                                     parts[1] if len(parts) > 1 else "")
        return {"reply": queued["message_ar"],
                "action": "termux_command",
                "command_id": queued.get("command_id")}
    return None


def handle_local_turn(db: Session, user: User, text: str) -> dict | None:
    """Handle a chat turn locally, or return None for the AI provider."""
    termux = _termux_turn(db, user, text)
    if termux is not None:
        return termux
    if _contains(text, _SECRET_ASK):
        return {
            "reply": "لا، مقدرش أقول أي مفتاح أو قيمة سرية، لا في الشات "
                     "ولا في أي رد. المفاتيح بتتقرأ داخلياً من ملف "
                     "البيئة المحلي وبتستخدم في مكانها بس. لو محتاج "
                     "تغير مفتاح، غيره إنت في ملف البيئة أو الخزنة.",
            "action": "secret_refused",
            "vax_key_configured": vax_key_configured(),
        }
    if _contains(text, _CAPABILITY_ASK):
        return {
            "reply": "أقدر أعمل حاجات كتير يا صابر، وأولها الفحص من "
                     "الشات نفسه:\n"
                     "- «افحص النظام»: حالة الأنظمة السبعة وصحة النظام.\n"
                     "- «افحص مختبر تدريب»: فحص تدريب ونتائجه واللي فاتني.\n"
                     "- «افحص اسم-الموقع»: فحص سلبي حقيقي للهيدرز، "
                     "بشرط إذن مكتوب مسجل من صاحب الموقع، ومن غير إذن "
                     "هرفض وأطلب الإذن.\n"
                     "- «شغل الرادار» و«الخصوصية» و«حالة التشفير» و«حالة الخزنة» و«عرض الكود» و«حالة التجربة» و«ذاكرتك» و«الأدوات» و«مهامي» و«إشعاراتي»: كل الأنظمة من الشات.\n"
                     "- ابعت صورة بالمشبك وهشوفها وأوصفها لك.\n"
                     "- أسئلة عامة وتعليمية وبرمجة وكتابة وترجمة وتنظيم.\n"
                     "قولي تحب نبدأ بإيه؟",
            "action": "capabilities",
        }
    if _contains(text, _PERMISSION_REGISTER_ASK):
        return _register_permission_turn(db, user, text)
    if _contains(text, _TRAINING_LAB_ASK):
        company = lab_company.scan_lab_company()
        labs = training_labs.scan_all_training_labs()
        lines = [company["banner_ar"], company["summary_ar"],
                 labs["scope_ar"], ""]
        for lab in labs["labs"]:
            lines.append(lab["summary_ar"])
        lines.append(
            f"المجموع في مختبرات التدريب: {labs['found_count']} من "
            f"{labs['total_count']}، واللي فاتني محتاج اختبار تفاعلي "
            "بإذن جوه مختبر شغال فعلاً.")
        return {"reply": "\n".join(lines), "action": "training_lab_scan",
                "mode": "training", "is_real_scan": False,
                "report": {"company": company, "labs": labs}}
    domain = _extract_domain(text)
    if domain and ("افحص" in text or "فحص" in text
                   or "scan" in text.casefold()):
        return _real_site_scan_turn(db, user, domain)
    if _contains(text, _TRAINING_COMPANY_ASK):
        report = lab_company.scan_lab_company()
        lines = [report["banner_ar"], report["summary_ar"],
                 report["scope_ar"], "", "اللي لقيته:"]
        lines += [f"- [{item['severity']}] {item['title_ar']}"
                  for item in report["found"]]
        lines += ["", "اللي فاتني ومحتاج قرار واختبار تفاعلي:"]
        lines += [f"- [{item['severity']}] {item['title_ar']}"
                  for item in report["missed"]]
        return {"reply": "\n".join(lines), "action": "lab_company_scan",
                "mode": "training", "is_real_scan": False,
                "report": report}
    if _contains(text, _REAL_COMPANY_ASK):
        normalized = normalize_text(text)
        target = ""
        for record in scan_modes.list_authorizations(db, user):
            candidates = (record.target, record.company_name)
            if any(normalize_text(item) in normalized for item in candidates):
                target = record.target
                break
        gate = scan_modes.real_scan_gate(db, user, target)
        return {
            "reply": gate["reply_ar"],
            "action": (
                "real_scan_authorized_no_scan_performed"
                if gate["allowed"] else "real_scan_refused_no_permission"
            ),
            "mode": "real",
            "scan_performed": False,
            "gate": gate,
        }
    if _contains(text, _LABS_ASK):
        report = training_labs.scan_all_training_labs()
        lines = [report["banner_ar"], report["scope_ar"], ""]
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
                "action": "training_labs_scan", "mode": "training",
                "is_real_scan": False, "report": report}
    system_turn = chat_systems.handle_system_turn(db, user, text)
    if system_turn is not None:
        return system_turn
    if _contains(text, _INSPECT_ASK):
        result = vax_svc.run(db, user, command="امسح بالرادار",
                              text=text)
        health = ""
        for step in result.get("results", []):
            if step.get("step") == "radar.scan":
                health = (f" درجة صحة النظام {step.get('health_score')}"
                          f"/100، والتنبيهات {step.get('alerts')}.")
        board = vax_svc.systems_status(db, user)
        return {
            "reply": "فحصت النظام بنفسي عبر VAX. "
                     + board["summary_ar"] + health,
            "action": "vax_inspect",
            "vax": {"status": result["status"],
                     "systems": result["systems"],
                     "duration_ms": result["duration_ms"]},
        }
    # Quick replies are only for tiny standalone turns (a greeting, a
    # thanks, "كمل"). A real question that merely contains a keyword
    # like سلام/ساعدني/تمام must reach the AI, not a canned reply.
    if len(text.split()) <= 3:
        quick = quickreply.quick_reply(db, user, text)
    else:
        quick = {"reply": None, "intent": "unknown"}
    if quick["reply"]:
        return {"reply": quick["reply"], "action": "quick_reply",
                "intent": quick["intent"]}
    return None
