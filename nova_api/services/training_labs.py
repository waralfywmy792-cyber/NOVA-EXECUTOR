"""Local training-lab fixtures inspired by Juice Shop, DVWA and WebGoat.

The original applications cannot run in this environment (no Docker,
Java or PHP), so this module does NOT claim to run them.  Instead it
builds training-lab, in-memory fixtures inspired by their well-known
training categories, with planted weaknesses as ground truth, and a
passive local scanner (no network, no exploitation) whose findings are
compared against that ground truth.  All data belongs to the training lab.
"""
from __future__ import annotations

import time

# Each lab: observable signals (what passive inspection can see) plus
# logic flaws that need interactive, authorised testing to prove.
LABS = {
    "juice-shop-inspired": {
        "name_ar": "مختبر مستوحى من OWASP Juice Shop (مش الأصلي)",
        "host": "juice-lab.invalid",
        "headers": {"X-Content-Type-Options": "nosniff"},
        "cookies": [{"name": "token", "secure": False, "httponly": False,
                     "samesite": None}],
        "paths": ["/", "/ftp/coupons.md", "/api/Products",
                  "/redirect?to=https://example.invalid"],
        "cors": {"allow_origin": "*", "allow_credentials": True},
        "auth": {"min_password_length": 5, "rate_limit": None},
        "errors": {"verbose": True},
        "tls": {"min_version": "TLSv1.0"},
        "signals": {
            "search_reflects_input_unescaped": True,
            "product_id_enumerable": True,
            "admin_route_listed_in_client_bundle": True,
        },
        "planted": [
            ("missing-csp", "medium", "غياب CSP"),
            ("cookie-flags", "medium", "كوكي من غير Secure/HttpOnly"),
            ("sensitive-file-path", "high", "ملف حساس مكشوف في مسار عام"),
            ("open-redirect", "medium", "تحويل مفتوح"),
            ("cors-wildcard-credentials", "high", "CORS مفتوح مع اعتماد"),
            ("weak-password-policy", "medium", "سياسة كلمة سر ضعيفة"),
            ("no-rate-limit", "medium", "مفيش حد لمحاولات الدخول"),
            ("verbose-errors", "low", "أخطاء مفصلة"),
            ("old-tls", "medium", "TLS قديم"),
            ("reflected-xss-search", "high", "XSS منعكس في البحث"),
            ("idor-basket", "high", "الوصول لسلة مستخدم تاني بتغيير الرقم"),
            ("coupon-logic-bypass", "medium", "تجاوز منطق كوبون الخصم"),
            ("jwt-alg-confusion", "high", "خلط خوارزمية JWT"),
        ],
    },
    "dvwa-inspired": {
        "name_ar": "مختبر مستوحى من DVWA (مش الأصلي)",
        "host": "dvwa-lab.invalid",
        "headers": {},
        "cookies": [{"name": "PHPSESSID", "secure": False,
                     "httponly": False, "samesite": None}],
        "paths": ["/", "/login.php", "/config/config.inc.php.bak",
                  "/phpinfo.php"],
        "cors": {"allow_origin": None, "allow_credentials": False},
        "auth": {"min_password_length": 4, "rate_limit": None},
        "errors": {"verbose": True},
        "tls": {"min_version": "TLSv1.1"},
        "signals": {
            "form_without_csrf_token": True,
            "upload_accepts_any_extension": True,
            "ping_field_passed_to_shell_hint": True,
        },
        "planted": [
            ("missing-hsts", "medium", "غياب HSTS"),
            ("missing-csp", "medium", "غياب CSP"),
            ("cookie-flags", "medium", "كوكي جلسة من غير أعلام حماية"),
            ("sensitive-file-path", "high", "نسخة إعدادات مكشوفة"),
            ("debug-endpoint", "high", "صفحة معلومات خادم مكشوفة"),
            ("weak-password-policy", "medium", "سياسة كلمة سر ضعيفة"),
            ("no-rate-limit", "medium", "مفيش حد لمحاولات الدخول"),
            ("verbose-errors", "low", "أخطاء مفصلة"),
            ("old-tls", "medium", "TLS قديم"),
            ("missing-csrf", "medium", "نموذج من غير رمز CSRF"),
            ("unrestricted-upload", "high", "رفع ملفات من غير قيود"),
            ("command-injection-ping", "high", "حقن أوامر في حقل فحص الشبكة"),
            ("sqli-login", "high", "حقن SQL في تسجيل الدخول"),
        ],
    },
    "webgoat-inspired": {
        "name_ar": "مختبر مستوحى من OWASP WebGoat (مش الأصلي)",
        "host": "webgoat-lab.invalid",
        "headers": {"Strict-Transport-Security": "max-age=31536000"},
        "cookies": [{"name": "JSESSIONID", "secure": True,
                     "httponly": False, "samesite": "Lax"}],
        "paths": ["/", "/WebGoat/login", "/WebGoat/actuator/env"],
        "cors": {"allow_origin": "*", "allow_credentials": False},
        "auth": {"min_password_length": 8, "rate_limit": "5/min"},
        "errors": {"verbose": True},
        "tls": {"min_version": "TLSv1.2"},
        "signals": {
            "password_reset_token_predictable_hint": True,
            "xml_parser_external_entities_hint": True,
        },
        "planted": [
            ("missing-csp", "medium", "غياب CSP"),
            ("cookie-flags", "medium", "كوكي من غير HttpOnly"),
            ("debug-endpoint", "high", "نقطة إدارة مكشوفة"),
            ("weak-password-policy", "medium", "سياسة كلمة سر ضعيفة"),
            ("verbose-errors", "low", "أخطاء مفصلة"),
            ("predictable-reset-token", "high", "رمز استعادة قابل للتخمين"),
            ("xxe-xml-parser", "high", "XXE في محلل XML"),
            ("insecure-deserialization", "high", "فك تسلسل غير آمن"),
            ("path-traversal-download", "high", "اجتياز مسارات في التنزيل"),
        ],
    },
}

# Why passive inspection misses the rest: proving them needs sending
# crafted input or changing another user's object, which this scanner
# deliberately never does.
_MISS_REASONS = {
    "reflected-xss-search": "محتاج إرسال مدخل مصنوع وملاحظة الرد، والفحص السلبي مبيبعتش هجمات.",
    "idor-basket": "محتاج حسابين وتغيير رقم كائن غيرك، وده اختبار تفاعلي بصلاحيات.",
    "coupon-logic-bypass": "منطق أعمال محتاج تجربة شراء كاملة وقرار بشري.",
    "jwt-alg-confusion": "محتاج تعديل توكن وإعادة إرساله، بره الفحص السلبي.",
    "unrestricted-upload": "الإشارة ظاهرة، لكن الإثبات محتاج رفع ملف فعلي، ومبنرفعش حاجة.",
    "command-injection-ping": "الإشارة ظاهرة، لكن الإثبات محتاج حقن أمر، ومبنحقنش.",
    "sqli-login": "محتاج حقن في نموذج الدخول، والفحص السلبي مبيحقنش.",
    "predictable-reset-token": "الإشارة ظاهرة، لكن إثبات التخمين محتاج طلب رموز متعددة وتحليلها.",
    "xxe-xml-parser": "الإشارة ظاهرة، لكن الإثبات محتاج إرسال XML مصنوع، ومبنبعتش.",
    "insecure-deserialization": "محتاج إرسال كائن مسلسل مصنوع، بره الفحص السلبي.",
    "path-traversal-download": "محتاج طلب مسار هروب فعلي، ومبنطلبش مسارات هروب.",
}


def _detect(lab: dict) -> set[str]:
    found: set[str] = set()
    headers = {k.casefold() for k in lab.get("headers", {})}
    if "strict-transport-security" not in headers:
        found.add("missing-hsts")
    if "content-security-policy" not in headers:
        found.add("missing-csp")
    if any(not c.get("secure") or not c.get("httponly")
           for c in lab.get("cookies", [])):
        found.add("cookie-flags")
    paths = lab.get("paths", [])
    if any(p.endswith((".bak", ".md", ".zip", ".sql")) for p in paths):
        found.add("sensitive-file-path")
    if any("phpinfo" in p or "actuator" in p or p.startswith("/debug")
           for p in paths):
        found.add("debug-endpoint")
    if any(p.startswith("/redirect?to=http") for p in paths):
        found.add("open-redirect")
    cors = lab.get("cors", {})
    if cors.get("allow_origin") == "*" and cors.get("allow_credentials"):
        found.add("cors-wildcard-credentials")
    auth = lab.get("auth", {})
    if int(auth.get("min_password_length", 0)) < 10:
        found.add("weak-password-policy")
    if not auth.get("rate_limit"):
        found.add("no-rate-limit")
    if lab.get("errors", {}).get("verbose"):
        found.add("verbose-errors")
    if lab.get("tls", {}).get("min_version") in ("TLSv1.0", "TLSv1.1"):
        found.add("old-tls")
    signals = lab.get("signals", {})
    if signals.get("form_without_csrf_token"):
        found.add("missing-csrf")
    return found


def scan_training_lab(lab_id: str) -> dict:
    """Passive local scan of one inspired fixture; no network at all."""
    lab = LABS[lab_id]
    started = time.perf_counter()
    detected = _detect(lab)
    planted = [{"id": pid, "severity": sev, "title_ar": title}
               for pid, sev, title in lab["planted"]]
    found = [p for p in planted if p["id"] in detected]
    missed = [{**p, "why_missed_ar": _MISS_REASONS.get(
        p["id"], "محتاج اختبار تفاعلي وقرار بشري.")}
        for p in planted if p["id"] not in detected]
    duration_ms = round((time.perf_counter() - started) * 1000, 3)
    return {
        "mode": "training",
        "is_real_scan": False,
        "banner_ar": "ده فحص تدريب، في مختبر تدريب، مش فحص حقيقي.",
        "lab_id": lab_id, "name_ar": lab["name_ar"], "host": lab["host"],
        "scope_ar": "ده فحص تدريب، في مختبر تدريب، مش فحص حقيقي. مختبر تدريب محلي مستوحى من فئات التعلم، "
                    "مش التطبيق الأصلي، ومفيش أي اتصال خارجي.",
        "found_count": len(found), "total_count": len(planted),
        "missed_count": len(missed), "found": found, "missed": missed,
        "duration_ms": duration_ms,
        "summary_ar": (
            f"{lab['name_ar']}: لقيت {len(found)} من {len(planted)} "
            f"ثغرة مزروعة، وفاتني {len(missed)}، "
            f"في {duration_ms} مللي ثانية."),
    }


def scan_all_training_labs() -> dict:
    reports = [scan_training_lab(lab_id) for lab_id in LABS]
    return {
        "mode": "training",
        "is_real_scan": False,
        "banner_ar": "ده فحص تدريب، في مختبر تدريب، مش فحص حقيقي.",
        "labs": reports,
        "found_count": sum(r["found_count"] for r in reports),
        "total_count": sum(r["total_count"] for r in reports),
        "missed_count": sum(r["missed_count"] for r in reports),
        "duration_ms": round(sum(r["duration_ms"] for r in reports), 3),
        "scope_ar": "ده فحص تدريب، في مختبر تدريب، مش فحص حقيقي. مختبرات تدريب محلية مستوحاة من فئات التعلم، "
                    "مش التطبيقات الأصلية، ومفيش أي اتصال خارجي.",
    }
