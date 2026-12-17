"""Every VAX system, reachable by talking in the chat.

Natural Arabic commands route here and return real data or real
actions from the specialised services (radar, stealth, encryption,
vault, code view, trial, memory, tools, tasks, notifications,
metrics, VAX core).  Anything that is not a clear system command
returns None so the general AI answers instead.
"""
from __future__ import annotations

import json

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from vax_api.models import Task, User, VaultSecret
from vax_api.services import codeview, crypto, memory as memory_svc
from vax_api.services import metrics, notifications, radar, stealth
from vax_api.services import tools as tools_svc
from vax_api.services import trial, vault
from vax_api.services import vax as vax_svc
from vax_api.services.memory import normalize_text

_COMMANDS_HELP = (
    "كل الأنظمة شغالة من الشات نفسه، قول أي واحدة:\n"
    "- «حالة الأنظمة» أو «افحص النظام»: لوحة الأنظمة السبعة.\n"
    "- «شغل الرادار»: مسح حقيقي لصحة الخادم والتنبيهات.\n"
    "- «الخصوصية»: نظام التخفي، أو «اخفي البيانات من: النص».\n"
    "- «حالة التشفير»، أو «شفر النص ده: كلامك»، أو «فك تشفير آخر نص».\n"
    "- «حالة الخزنة»: مفاتيحك المحفوظة من غير ما قيمها تظهر.\n"
    "- «عرض الكود»: ملفات المشروع، أو «دور في الكود عن كلمة».\n"
    "- «حالة التجربة» أو «ابدأ التجربة».\n"
    "- «ذاكرتك» أو «افتكر إن ...» أو «دور في ذاكرتك عن ...».\n"
    "- «الأدوات» و«مهامي» و«إشعاراتي» و«إحصائياتي».\n"
    "- «افحص مختبر تدريب» وفحص موقع حقيقي بإذن مكتوب مسجل.\n"
    "- ابعت صورة بالمشبك وهشوفها وأوصفها لك.\n"
    "وأي سؤال عام تاني بيروح للذكاء الاصطناعي على طول."
)


def _has(norm: str, *phrases: str) -> bool:
    return any(normalize_text(p) in norm for p in phrases)


def _after(text: str, *markers: str) -> str:
    """Text after the first marker (colon style commands)."""
    lowered = text.casefold()
    for marker in markers:
        idx = lowered.find(marker.casefold())
        if idx >= 0:
            rest = text[idx + len(marker):].strip(" :：-")
            if rest:
                return rest
    return ""


def _reply(text: str, action: str, **extra) -> dict:
    return {"reply": text, "action": action, **extra}


def _radar_turn(db: Session, user: User) -> dict:
    result = radar.scan(db, user)
    health = result["health"]
    snap = result["snapshot"]
    lines = [f"📡 الرادار مسح دلوقتي: صحة النظام "
             f"{health.get('score')}/100 — {health.get('summary_ar', '')}"]
    for key, label in (("database_ok", "قاعدة البيانات"),
                       ("tasks_total", "المهام"), ("agents_total", "الوكلاء"),
                       ("approvals_pending", "موافقات مستنية"),
                       ("notifications_unread", "إشعارات مش مقروءة")):
        if key in snap:
            value = snap[key]
            if isinstance(value, bool):
                value = "شغالة" if value else "فيها مشكلة"
            lines.append(f"- {label}: {value}")
    if result["alerts"]:
        lines.append("التنبيهات:")
        lines += [f"- [{a['severity']}] {a['message_ar']}"
                  for a in result["alerts"][:8]]
    else:
        lines.append("مفيش تنبيهات، كله تمام.")
    return _reply("\n".join(lines), "radar_scan", health=health)


def _systems_turn(db: Session, user: User) -> dict:
    board = vax_svc.systems_status(db, user)
    lines = [f"🛡️ {board['summary_ar']} "
             f"صحة النظام {board['health'].get('score')}/100."]
    for system in board["systems"]:
        lines.append(f"- {system['name_ar']} ({system['name_en']}): "
                     f"{system['role_ar']}")
    lines += ["", _COMMANDS_HELP]
    return _reply("\n".join(lines), "systems_status")


def _stealth_turn(db: Session, user: User, text: str, norm: str) -> dict:
    payload = _after(text, "اخفي البيانات من", "نقي النص", "نقح النص",
                     "افحص النص ده", "افحص النص")
    if payload:
        if _has(norm, "اخفي", "نقي", "نقح"):
            result = stealth.redact(payload)
            public = result.public()
            return _reply(
                f"🕶️ نظام التخفي نقّح النص، خفى {public['total']} "
                f"عنصر حساس:\n{result.text}", "stealth_redact")
        report = stealth.stealth_report(payload)
        return _reply(f"🕶️ {report.get('summary_ar', 'اتفحص النص.')} "
                      f"العناصر الحساسة: {report.get('total', 0)}.",
                      "stealth_scan")
    return _reply(
        "🕶️ نظام التخفي شغال: بيكشف ويخفي الأسرار والبيانات الحساسة "
        "(مفاتيح، إيميلات، أرقام) قبل ما تطلع بره. جرب: "
        "«اخفي البيانات من: إيميلي x@example.com» أو "
        "«افحص النص ده: كلامك».", "stealth_status")


def _crypto_turn(db: Session, user: User, text: str, norm: str) -> dict:
    if _has(norm, "فك تشفير", "فك التشفير"):
        rows = memory_svc.list_memories(db, user.id, query="vax-envelope",
                                        limit=1)
        items = rows if isinstance(rows, list) else rows.get("items", [])
        if not items:
            return _reply("لسه مفيش نص مشفر من الشات أفكه. شفر الأول: "
                          "«شفر النص ده: كلامك».", "crypto_no_envelope")
        try:
            envelope = json.loads(items[0]["content"] if isinstance(items[0], dict) else items[0].content)
            result = crypto.decrypt_text(db, user, envelope)
        except Exception as exc:
            return _reply(f"فك التشفير متعملش: {exc}", "crypto_decrypt_failed")
        return _reply(f"🔓 فكيت آخر نص مشفر:\n{result['text']}",
                      "crypto_decrypt")
    payload = _after(text, "شفر النص ده", "شفر النص", "شفر ده", "شفر")
    if payload and _has(norm, "شفر"):
        try:
            if not crypto.status(db, user)["keys"]["active"]:
                crypto.create_key(db, user)
            envelope = crypto.encrypt_text(db, user, payload)
        except Exception as exc:
            return _reply(f"التشفير متعملش: {exc}", "crypto_encrypt_failed")
        memory_svc.create_memory(
            db, user.id, "vax-envelope آخر نص مشفر من الشات",
            json.dumps(envelope), tags=["vax-envelope"], importance=2)
        return _reply(
            f"🔐 {envelope['summary_ar']} الظرف المشفر اتحفظ في ذاكرتك "
            "المشفرة، وقولي «فك تشفير آخر نص» أرجعهولك. النص الأصلي "
            "مش باين في أي مكان.", "crypto_encrypt")
    status = crypto.status(db, user)
    return _reply(
        f"🔐 نظام التشفير شغال ({status['algorithm']}). "
        f"{status['summary_ar']} جرب: «شفر النص ده: كلامك».",
        "crypto_status")


def _vault_turn(db: Session, user: User) -> dict:
    total = db.scalar(select(func.count(VaultSecret.id)).where(
        VaultSecret.user_id == user.id)) or 0
    active = db.scalar(select(func.count(VaultSecret.id)).where(
        VaultSecret.user_id == user.id,
        VaultSecret.is_active.is_(True))) or 0
    configured = vault.vault_key_configured()
    return _reply(
        f"🏦 الخزنة {'متظبطة وشغالة' if configured else 'لسه مش متظبطة'} "
        f"على الخادم. مفاتيح محفوظة: {total}، شغالة: {active}. "
        "القيم نفسها عمرها ما بتظهر في الشات ولا في أي رد.",
        "vault_status")


def _codeview_turn(text: str, norm: str) -> dict:
    query = _after(text, "دور في الكود عن", "ابحث في الكود عن",
                   "دور في الكود", "ابحث في الكود")
    if query:
        result = codeview.search(query, limit=10)
        hits = result.get("hits") or result.get("results") or []
        if not hits:
            return _reply(f"👁️ دورت في الكود عن «{query}» وملقيتش حاجة.",
                          "codeview_search")
        lines = [f"👁️ لقيت {len(hits)} نتيجة عن «{query}»:"]
        for hit in hits[:10]:
            lines.append(f"- {hit.get('path')}:{hit.get('line', '')} "
                         f"{str(hit.get('text', ''))[:90]}")
        return _reply("\n".join(lines), "codeview_search")
    stats = codeview.stats()
    listing = codeview.list_files(limit=15)
    files = listing.get("files") or []
    lines = [f"👁️ عرض الكود (قراءة بس، مفيش تعديل): "
             f"{stats.get('files', stats.get('total_files', len(files)))} "
             f"ملف، {stats.get('lines', stats.get('total_lines', '?'))} سطر."]
    lines += [f"- {f.get('path', f) if isinstance(f, dict) else f}"
              for f in files[:15]]
    lines.append("قولي «دور في الكود عن كلمة» وأدور لك.")
    return _reply("\n".join(lines), "codeview_list")


def _trial_turn(db: Session, user: User, norm: str) -> dict:
    if _has(norm, "ابدأ التجربة", "ابدا التجربة", "شغل التجربة"):
        result = trial.start(db, user)
    else:
        result = trial.status(db, user)
    summary = result.get("summary_ar") or result.get("message_ar") or ""
    state = result.get("state") or result.get("status") or ""
    remaining = result.get("remaining_seconds")
    extra = f" فاضل {remaining} ثانية." if remaining is not None else ""
    return _reply(f"⏱️ نظام التجربة: {summary or state}.{extra}",
                  "trial_status", trial=result)


def _memory_turn(db: Session, user: User, text: str, norm: str) -> dict | None:
    remember = _after(text, "افتكر إن", "افتكر ان", "افتكر", "احفظ إن",
                      "احفظ ان")
    if remember and _has(norm, "افتكر", "احفظ"):
        entry = memory_svc.create_memory(
            db, user.id, remember[:80], remember, importance=3)
        return _reply(f"🧠 حفظتها في ذاكرتي: «{remember}» "
                      f"(رقم {str(entry.id)[:8]}).", "memory_create")
    query = _after(text, "دور في ذاكرتك عن", "ابحث في ذاكرتك عن",
                   "فاكر ايه عن", "فاكر إيه عن")
    if query:
        rows = memory_svc.search_memories(db, user.id, query=query, limit=5)
        items = rows if isinstance(rows, list) else rows.get("items", [])
        if not items:
            return _reply(f"🧠 دورت في ذاكرتي عن «{query}» وملقيتش حاجة.",
                          "memory_search")
        lines = [f"🧠 اللي فاكره عن «{query}»:"]
        lines += [f"- {i.get('title')}: {str(i.get('content', ''))[:120]}"
                  for i in items[:5]]
        return _reply("\n".join(lines), "memory_search")
    if _has(norm, "ذاكرتك", "الذاكرة", "ذاكرتي"):
        summary = memory_svc.memory_summary(db, user.id)
        return _reply(f"🧠 {summary['summary']} قولي «افتكر إن ...» "
                      "أحفظ، أو «دور في ذاكرتك عن ...» أفتكر.",
                      "memory_summary")
    return None


def _tools_turn() -> dict:
    stats = tools_svc.tool_stats()
    cats = ", ".join(f"{c.get('name', c.get('category', ''))} "
                     f"({c.get('count', c.get('tools', ''))})"
                     for c in stats["categories"][:10])
    return _reply(f"🧰 عندي {stats['total']} أداة مسجلة بصلاحيات "
                  f"وموافقات. التصنيفات: {cats}.", "tools_status")


def _tasks_turn(db: Session, user: User) -> dict:
    rows = db.scalars(select(Task).where(Task.user_id == user.id)
                      .order_by(Task.created_at.desc()).limit(10)).all()
    if not rows:
        return _reply("📋 لسه مفيش مهام محفوظة عندك.", "tasks_list")
    lines = [f"📋 آخر {len(rows)} مهمة:"]
    lines += [f"- [{row.status}] {row.title}" for row in rows]
    return _reply("\n".join(lines), "tasks_list")


def _notifications_turn(db: Session, user: User) -> dict:
    stats = notifications.notification_stats(db, user)
    unread = stats.get("unread", stats.get("unread_count", 0))
    total = stats.get("total", stats.get("total_count", 0))
    return _reply(f"🔔 إشعاراتك: {total} إجمالاً، {unread} لسه مش مقروءة.",
                  "notifications_status")


def _metrics_turn(db: Session, user: User) -> dict:
    totals = metrics.user_totals(db, user)
    health = metrics.workspace_health(db, user)
    return _reply(
        f"📊 إحصائياتك: {json.dumps(totals, ensure_ascii=False)[:400]}\n"
        f"صحة مساحة العمل: {health.get('score', health.get('summary_ar', ''))}",
        "metrics_status")


def handle_system_turn(db: Session, user: User, text: str) -> dict | None:
    """Route a clear system command; None lets the AI answer."""
    norm = normalize_text(text)
    short = len(text.split()) <= 6
    if _has(norm, "كل الانظمة", "كل الأنظمة", "حالة الأنظمة",
            "حاله الانظمه", "الانظمة اللي", "الأنظمة اللي",
            "فعل الانظمة", "فعل الأنظمة", "شغل الانظمة", "شغل الأنظمة",
            "اوامر الانظمة", "أوامر الأنظمة", "افحص النظام",
            "افحص الانظمة", "افحص الأنظمة"):
        return _systems_turn(db, user)
    if _has(norm, "شغل الرادار", "امسح بالرادار", "حالة الرادار",
            "حاله الرادار", "تنبيهات الرادار", "شوف الرادار",
            "الرادار") and short:
        return _radar_turn(db, user)
    if _has(norm, "اخفي البيانات", "نقي النص", "نقح النص",
            "افحص النص ده", "نظام التخفي") or (
            _has(norm, "الخصوصية", "التخفي") and short):
        return _stealth_turn(db, user, text, norm)
    if _has(norm, "شفر النص", "شفر ده", "فك تشفير", "فك التشفير",
            "حالة التشفير", "نظام التشفير") or (
            _has(norm, "التشفير") and short):
        return _crypto_turn(db, user, text, norm)
    if _has(norm, "حالة الخزنة", "حاله الخزنه", "الخزنة الآمنة",
            "خزنتي") or (_has(norm, "الخزنة", "الخزنه") and short):
        return _vault_turn(db, user)
    if _has(norm, "عرض الكود", "اعرض الكود", "شوف الكود",
            "دور في الكود", "ابحث في الكود", "ملفات المشروع"):
        return _codeview_turn(text, norm)
    if _has(norm, "حالة التجربة", "ابدأ التجربة", "ابدا التجربة",
            "شغل التجربة", "نظام التجربة") or (
            _has(norm, "التجربة", "التجربه") and short):
        return _trial_turn(db, user, norm)
    memory = _memory_turn(db, user, text, norm)
    if memory is not None:
        return memory
    if _has(norm, "الأدوات", "الادوات", "أدواتك") and short:
        return _tools_turn()
    if _has(norm, "مهامي", "المهام") and short:
        return _tasks_turn(db, user)
    if _has(norm, "إشعاراتي", "اشعاراتي", "الإشعارات") and short:
        return _notifications_turn(db, user)
    if _has(norm, "إحصائياتي", "احصائياتي", "المقاييس") and short:
        return _metrics_turn(db, user)
    if _has(norm, "حالة VAX", "النظام الرئيسي", "طلبات VAX") and short:
        stats = vax_svc.stats(db, user)
        return _reply(f"🧭 VAX الرئيسي: {stats['total_requests']} طلب "
                      f"اتنفذ، حسب النظام: {stats['by_system']}.",
                      "vax_core_status")
    return None
