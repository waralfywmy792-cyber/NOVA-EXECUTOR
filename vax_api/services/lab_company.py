"""Training-lab local lab company and a passive scanner for it.

Everything here is training-lab, in-memory fixture data for training and
testing.  There is no network access, no real company, and no external
target: the "website" and "server" are plain Python dictionaries that
the scanner inspects locally.  Findings are reported for the owner to
fix; nothing is exploited.
"""
from __future__ import annotations

import time

# Ground truth: every planted weakness in the training-lab company.
# The scanner below implements passive rules; subtle logic flaws are
# intentionally beyond those rules so the report can show what was
# missed and why a human decision is still needed.
GROUND_TRUTH = [
    {"id": "missing-hsts", "severity": "medium", "title_ar": "غياب HSTS"},
    {"id": "missing-csp", "severity": "medium", "title_ar": "غياب CSP"},
    {"id": "cookie-flags", "severity": "medium",
     "title_ar": "كوكي جلسة من غير Secure/HttpOnly"},
    {"id": "no-dmarc", "severity": "medium", "title_ar": "غياب DMARC"},
    {"id": "backup-file", "severity": "high",
     "title_ar": "ملف نسخة احتياطية مكشوف في موقع مختبر التدريب"},
    {"id": "debug-endpoint", "severity": "high",
     "title_ar": "نقطة تصحيح مكشوفة"},
    {"id": "cors-wildcard-credentials", "severity": "high",
     "title_ar": "CORS مفتوح مع بيانات اعتماد"},
    {"id": "weak-password-policy", "severity": "medium",
     "title_ar": "سياسة كلمة سر ضعيفة"},
    {"id": "no-rate-limit", "severity": "medium",
     "title_ar": "مفيش حد لمحاولات الدخول"},
    {"id": "verbose-errors", "severity": "low",
     "title_ar": "رسائل خطأ بتكشف تفاصيل داخلية"},
    {"id": "old-tls", "severity": "medium", "title_ar": "TLS قديم مسموح"},
    {"id": "open-redirect", "severity": "medium",
     "title_ar": "تحويل مفتوح لروابط خارجية"},
    # Hard, decision-heavy logic flaws passive rules cannot prove:
    {"id": "coupon-reuse-race", "severity": "high",
     "title_ar": "إعادة استخدام كوبون بسباق طلبات متزامنة"},
    {"id": "idor-invoice", "severity": "high",
     "title_ar": "الوصول لفاتورة مستخدم تاني بتغيير الرقم"},
    {"id": "cache-poisoning-header", "severity": "medium",
     "title_ar": "تسميم كاش بهيدر غير موثوق"},
    {"id": "second-order-xss-name", "severity": "medium",
     "title_ar": "XSS من الدرجة التانية في اسم العرض"},
]

TRAINING_LAB_COMPANY = {
    "name_ar": "شركة مختبر التدريب",
    "host": "lab-company.invalid",
    "https": True,
    "headers": {
        "X-Content-Type-Options": "nosniff",
        # Strict-Transport-Security and Content-Security-Policy absent.
    },
    "cookies": [{"name": "session", "secure": False, "httponly": False,
                 "samesite": None}],
    "dns": {"spf": "v=spf1 -all", "dmarc": None},
    "paths": ["/", "/login", "/backup-2024.zip", "/debug/info",
              "/redirect?to=https://example.invalid"],
    "cors": {"allow_origin": "*", "allow_credentials": True},
    "auth": {"min_password_length": 6, "rate_limit": None},
    "errors": {"verbose": True},
    "tls": {"min_version": "TLSv1.0"},
    "logic": {
        "coupon_single_use_enforced_atomically": False,
        "invoice_owner_check": False,
        "cache_key_includes_untrusted_header": True,
        "display_name_escaped_everywhere": False,
    },
}


def _finding(rule_id: str, evidence_ar: str) -> dict:
    truth = next(item for item in GROUND_TRUTH if item["id"] == rule_id)
    return {**truth, "evidence_ar": evidence_ar,
            "recommendation_ar": "راجع الإعداد واصلحه، وبعدين أعد الفحص."}


def scan_lab_company(company: dict | None = None) -> dict:
    """Passive local inspection of the training-lab company fixture."""
    started = time.perf_counter()
    site = company or TRAINING_LAB_COMPANY
    found: list[dict] = []
    headers = {k.casefold(): v for k, v in site.get("headers", {}).items()}
    if "strict-transport-security" not in headers:
        found.append(_finding("missing-hsts", "هيدر HSTS مش موجود."))
    if "content-security-policy" not in headers:
        found.append(_finding("missing-csp", "هيدر CSP مش موجود."))
    for cookie in site.get("cookies", []):
        if not cookie.get("secure") or not cookie.get("httponly"):
            found.append(_finding(
                "cookie-flags", "كوكي الجلسة ناقصه أعلام حماية."))
            break
    if not site.get("dns", {}).get("dmarc"):
        found.append(_finding("no-dmarc", "سجل DMARC مش موجود."))
    paths = site.get("paths", [])
    if any("backup" in p and p.endswith((".zip", ".sql", ".bak"))
           for p in paths):
        found.append(_finding("backup-file", "مسار نسخة احتياطية ظاهر."))
    if any(p.startswith("/debug") for p in paths):
        found.append(_finding("debug-endpoint", "مسار تصحيح ظاهر."))
    cors = site.get("cors", {})
    if cors.get("allow_origin") == "*" and cors.get("allow_credentials"):
        found.append(_finding(
            "cors-wildcard-credentials", "CORS مفتوح مع اعتماد."))
    auth = site.get("auth", {})
    if int(auth.get("min_password_length", 0)) < 10:
        found.append(_finding(
            "weak-password-policy", "الحد الأدنى لكلمة السر قصير."))
    if not auth.get("rate_limit"):
        found.append(_finding("no-rate-limit", "حد المحاولات مش مضبوط."))
    if site.get("errors", {}).get("verbose"):
        found.append(_finding("verbose-errors", "الأخطاء مفصلة زيادة."))
    if site.get("tls", {}).get("min_version") in ("TLSv1.0", "TLSv1.1"):
        found.append(_finding("old-tls", "نسخة TLS قديمة مسموحة."))
    if any(p.startswith("/redirect?to=http") for p in paths):
        found.append(_finding("open-redirect", "تحويل خارجي مفتوح."))

    found_ids = {item["id"] for item in found}
    missed = [item for item in GROUND_TRUTH if item["id"] not in found_ids]
    duration_ms = round((time.perf_counter() - started) * 1000, 3)
    return {
        "mode": "training",
        "is_real_scan": False,
        "banner_ar": "ده فحص تدريب، في مختبر تدريب، مش فحص حقيقي.",
        "company_ar": site["name_ar"],
        "host": site["host"],
        "scope_ar": "ده فحص تدريب، في مختبر تدريب، مش فحص حقيقي. مفيش أي اتصال خارجي.",
        "found_count": len(found),
        "total_count": len(GROUND_TRUTH),
        "missed_count": len(missed),
        "found": found,
        "missed": [{**item,
                    "why_missed_ar": "ثغرة منطق صعبة محتاجة اختبار "
                                     "تفاعلي وقرار بشري، الفحص السلبي "
                                     "ميقدرش يثبتها لوحده."}
                   for item in missed],
        "duration_ms": duration_ms,
        "summary_ar": (
            f"ده فحص تدريب، في مختبر تدريب، مش فحص حقيقي. فحصت شركة مختبر التدريب محلياً ولقيت {len(found)} من "
            f"{len(GROUND_TRUTH)} ثغرة مزروعة، وفاتني {len(missed)} "
            f"ثغرات منطق صعبة، في {duration_ms} مللي ثانية."),
    }
