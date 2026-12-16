"""Account email delivery, ready for a real provider.

Password-reset and email-verification tokens are only useful once a real
mail provider is configured (NOVA_EMAIL_PROVIDER=resend plus
NOVA_EMAIL_API_KEY and NOVA_EMAIL_FROM). Without that, delivery raises
EmailNotConfigured and callers must say so honestly instead of pretending
a message was sent. The raw token is only ever placed in the email link;
the database stores its SHA-256 hash.
"""
from __future__ import annotations

import html
import re

import httpx

from nova_api.config import settings


class EmailNotConfigured(RuntimeError):
    pass


class EmailDeliveryError(RuntimeError):
    pass


_SUBJECTS = {
    "password_reset": "Reset your NOVA EXECUTOR password",
    "email_verify": "Verify your NOVA EXECUTOR email",
}

_PATHS = {
    "password_reset": "/?reset_token=",
    "email_verify": "/?verify_token=",
}


def email_configured() -> bool:
    return bool(
        settings.email_provider.casefold() == "resend"
        and settings.email_api_key
        and settings.email_from
    )


def deliver_account_token(to_email: str, purpose: str, raw_token: str) -> str:
    """Send one account-token email. Returns the delivery status string."""
    if purpose not in _SUBJECTS:
        raise ValueError(f"unknown account email purpose: {purpose}")
    if not email_configured():
        raise EmailNotConfigured(
            "Email delivery is not configured on this server. "
            "Set NOVA_EMAIL_PROVIDER=resend, NOVA_EMAIL_API_KEY and NOVA_EMAIL_FROM."
        )
    if not _looks_like_email(to_email):
        raise EmailDeliveryError("Recipient email address is invalid.")
    link = settings.app_base_url.rstrip("/") + _PATHS[purpose] + raw_token
    rendered = render_account_email(purpose, link)
    return _send(to_email, rendered["subject"], rendered["text"],
                 rendered["html"])


def _send(to_email: str, subject: str, text: str, html_body: str) -> str:
    try:
        response = httpx.post(
            "https://api.resend.com/emails",
            headers={"Authorization": f"Bearer {settings.email_api_key}"},
            json={
                "from": settings.email_from,
                "to": [to_email],
                "subject": subject,
                "text": text,
                "html": html_body,
            },
            timeout=httpx.Timeout(20.0, connect=10.0),
        )
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise EmailDeliveryError("Email provider request failed.") from exc
    return "sent"


# ---------------------------------------------------------------------------
# Bilingual account-email templates. Rendering is pure and testable; the
# raw token only ever appears inside the action link, and every dynamic
# value is HTML-escaped before it reaches the HTML part.
# ---------------------------------------------------------------------------

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

_TEMPLATES = {
    "password_reset": {
        "subject_en": "Reset your NOVA EXECUTOR password",
        "subject_ar": "إعادة تعيين كلمة سر NOVA EXECUTOR",
        "intro_en": "We received a request to reset the password for "
                    "your NOVA EXECUTOR account.",
        "intro_ar": "وصلنا طلب لإعادة تعيين كلمة سر حسابك في NOVA EXECUTOR.",
        "action_en": "Reset password",
        "action_ar": "إعادة تعيين كلمة السر",
        "ignore_en": "If you did not request this, ignore this email: "
                     "your password stays unchanged and the link expires.",
        "ignore_ar": "لو مطلبتش ده، تجاهل الرسالة: كلمة سرك هتفضل زي ما "
                     "هي والرابط هينتهي.",
    },
    "email_verify": {
        "subject_en": "Verify your NOVA EXECUTOR email",
        "subject_ar": "تأكيد بريدك في NOVA EXECUTOR",
        "intro_en": "Confirm this email address for your NOVA EXECUTOR "
                    "account so account recovery can reach you.",
        "intro_ar": "أكّد عنوان البريد ده لحسابك في NOVA EXECUTOR عشان "
                    "استرجاع الحساب يوصلك عند الحاجة.",
        "action_en": "Verify email",
        "action_ar": "تأكيد البريد",
        "ignore_en": "If you did not create this account, ignore this "
                    "email and the link will expire unused.",
        "ignore_ar": "لو معملتش الحساب ده، تجاهل الرسالة والرابط هينتهي "
                    "من غير استخدام.",
    },
}

_NOTICES = {
    "password_changed": {
        "subject_en": "Your NOVA EXECUTOR password was changed",
        "subject_ar": "اتغيّرت كلمة سر NOVA EXECUTOR بتاعتك",
        "body_en": "Your password was just changed and every signed-in "
                   "session was signed out. If this was not you, reset "
                   "your password immediately.",
        "body_ar": "كلمة سرك اتغيّرت دلوقتي وكل الجلسات المفتوحة اتقفلت. "
                   "لو ده مش انت، غيّر كلمة سرك فوراً.",
    },
    "new_device_login": {
        "subject_en": "New device signed in to NOVA EXECUTOR",
        "subject_ar": "جهاز جديد سجّل دخول في NOVA EXECUTOR",
        "body_en": "A device we have not seen before signed in to your "
                   "account. Review your sessions and revoke anything "
                   "you do not recognise.",
        "body_ar": "جهاز مش متشاف قبل كده سجّل دخول لحسابك. راجع جلساتك "
                   "والغي أي جلسة متعرفهاش.",
    },
    "vault_rotation_reminder": {
        "subject_en": "A vault key is due for rotation",
        "subject_ar": "مفتاح في الخزنة جه وقت تدويره",
        "body_en": "One of your stored provider keys is old enough that "
                   "rotating it is recommended. Open the vault to see "
                   "which label is due; key values are never emailed.",
        "body_ar": "واحد من مفاتيح المزودين المخزنة بقى قديم ويُنصح "
                   "بتدويره. افتح الخزنة عشان تعرف أي اسم؛ قيم المفاتيح "
                   "مش بتتبعت في البريد أبداً.",
    },
    "sessions_revoked": {
        "subject_en": "Sessions signed out on NOVA EXECUTOR",
        "subject_ar": "اتقفلت جلسات في NOVA EXECUTOR",
        "body_en": "One or more signed-in sessions were revoked on your "
                   "account. If this was not you, change your password "
                   "and review the remaining sessions.",
        "body_ar": "جلسة أو أكتر اتلغت في حسابك. لو ده مش انت، غيّر "
                   "كلمة سرك وراجع الجلسات الباقية.",
    },
    "vault_secret_revoked": {
        "subject_en": "A vault key was revoked",
        "subject_ar": "اتلغى مفتاح في الخزنة",
        "body_en": "A stored provider key was revoked and will no "
                   "longer be used. The key value is never included "
                   "in email.",
        "body_ar": "مفتاح مزود مخزن اتلغى ومش هيتستخدم تاني. قيمة "
                   "المفتاح مش بتتبعت في البريد أبداً.",
    },
    "approval_requested": {
        "subject_en": "An action is waiting for your approval",
        "subject_ar": "في إجراء مستني موافقتك",
        "body_en": "A high-impact action is waiting for your explicit "
                   "approval. Nothing runs until you approve it, and "
                   "the request expires on its own.",
        "body_ar": "في إجراء مهم مستني موافقتك الصريحة. مفيش حاجة "
                   "هتتنفذ قبل ما توافق، والطلب بينتهي لوحده.",
    },
}


def _looks_like_email(value: str) -> bool:
    return bool(value) and len(value) <= 320 and bool(
        _EMAIL_RE.match(value.strip()))


def mask_email(email: str) -> str:
    """`sa***@example.com` — safe for logs, audit details, and UI hints."""
    value = (email or "").strip()
    if "@" not in value:
        return "***"
    local, domain = value.split("@", 1)
    visible = local[:2] if len(local) > 2 else local[:1]
    return f"{visible}***@{domain}"


def _expiry_sentence(purpose: str) -> tuple[str, str]:
    if purpose == "password_reset":
        minutes = settings.password_reset_minutes
        return (f"This link works once and expires in {minutes} minutes.",
                f"الرابط ده بيشتغل مرة واحدة وبينتهي بعد {minutes} دقيقة.")
    hours = settings.email_verify_hours
    return (f"This link works once and expires in {hours} hours.",
            f"الرابط ده بيشتغل مرة واحدة وبينتهي بعد {hours} ساعة.")


def render_account_email(purpose: str, link: str) -> dict:
    """Subject + plain-text + HTML for a token email, EN then AR."""
    if purpose not in _TEMPLATES:
        raise ValueError(f"unknown account email purpose: {purpose}")
    template = _TEMPLATES[purpose]
    expiry_en, expiry_ar = _expiry_sentence(purpose)
    subject = template["subject_en"]
    text = "\n".join([
        template["intro_en"], "",
        f"{template['action_en']}: {link}", "",
        expiry_en, template["ignore_en"],
        "NOVA EXECUTOR will never ask you for your password or vault keys "
        "by email.", "",
        "---", template["intro_ar"], "",
        f"{template['action_ar']}: {link}", "",
        expiry_ar, template["ignore_ar"],
        "NOVA EXECUTOR مش هيطلب منك كلمة سرك أو مفاتيح الخزنة بالبريد أبداً.",
    ])
    safe_link = html.escape(link, quote=True)
    html_body = (
        "<div style=\"font-family:system-ui,sans-serif;line-height:1.6\">"
        f"<p>{html.escape(template['intro_en'])}</p>"
        f"<p><a href=\"{safe_link}\">{html.escape(template['action_en'])}</a></p>"
        f"<p>{html.escape(expiry_en)} {html.escape(template['ignore_en'])}</p>"
        "<hr>"
        f"<p dir=\"rtl\" lang=\"ar\">{html.escape(template['intro_ar'])}</p>"
        f"<p dir=\"rtl\" lang=\"ar\"><a href=\"{safe_link}\">"
        f"{html.escape(template['action_ar'])}</a></p>"
        f"<p dir=\"rtl\" lang=\"ar\">{html.escape(expiry_ar)} "
        f"{html.escape(template['ignore_ar'])}</p>"
        "</div>"
    )
    return {"subject": subject, "text": text, "html": html_body}


def render_security_notice(purpose: str, detail: str = "") -> dict:
    """Token-free security notice (password changed, new device, ...)."""
    if purpose not in _NOTICES:
        raise ValueError(f"unknown security notice purpose: {purpose}")
    notice = _NOTICES[purpose]
    safe_detail = (detail or "").strip()[:200]
    text = "\n".join(filter(None, [
        notice["body_en"], safe_detail, "", "---", notice["body_ar"],
    ]))
    html_body = (
        "<div style=\"font-family:system-ui,sans-serif;line-height:1.6\">"
        f"<p>{html.escape(notice['body_en'])}</p>"
        + (f"<p>{html.escape(safe_detail)}</p>" if safe_detail else "")
        + "<hr>"
        f"<p dir=\"rtl\" lang=\"ar\">{html.escape(notice['body_ar'])}</p>"
        "</div>"
    )
    return {"subject": notice["subject_en"], "text": text, "html": html_body}


def deliver_security_notice(to_email: str, purpose: str,
                            detail: str = "") -> str:
    """Send a token-free notice; same honest not-configured behaviour."""
    if purpose not in _NOTICES:
        raise ValueError(f"unknown security notice purpose: {purpose}")
    if not email_configured():
        raise EmailNotConfigured(
            "Email delivery is not configured on this server. "
            "Set NOVA_EMAIL_PROVIDER=resend, NOVA_EMAIL_API_KEY and "
            "NOVA_EMAIL_FROM."
        )
    if not _looks_like_email(to_email):
        raise EmailDeliveryError("Recipient email address is invalid.")
    rendered = render_security_notice(purpose, detail)
    return _send(to_email, rendered["subject"], rendered["text"],
                 rendered["html"])


# ---------------------------------------------------------------------------
# Recipient validation, template catalogue and provider-error policy.
# Pure helpers so the account routes can explain a delivery outcome
# without ever logging a full address or a raw token.
# ---------------------------------------------------------------------------

_DISPOSABLE_DOMAINS = frozenset({
    "mailinator.com", "guerrillamail.com", "10minutemail.com",
    "tempmail.com", "throwaway.email", "yopmail.com",
})
_ROLE_LOCAL_PARTS = frozenset({
    "admin", "administrator", "postmaster", "webmaster", "support",
    "info", "sales", "noreply", "no-reply", "root",
})


def normalize_recipient(email: str) -> str:
    """Canonical recipient form: trimmed and case-folded, or empty."""
    return (email or "").strip().casefold()


def validate_recipient_address(email: str) -> dict:
    """Structured recipient check with warnings, never an exception.

    Disposable and role addresses are warnings, not refusals: the
    account owner may legitimately use either, but recovery mail to
    them is worth flagging before it becomes the only way back in.
    """
    value = normalize_recipient(email)
    issues: list[dict] = []

    def issue(code: str, en: str, ar: str, blocking: bool) -> None:
        issues.append({"code": code, "message_en": en,
                       "message_ar": ar, "blocking": blocking})

    if not value:
        issue("empty", "An email address is required.",
              "لازم عنوان بريد.", True)
    elif len(value) > 320:
        issue("too_long", "This email address is too long.",
              "عنوان البريد ده طويل جداً.", True)
    elif any(char.isspace() or ord(char) < 32 for char in value):
        issue("whitespace", "Email addresses cannot contain spaces.",
              "عناوين البريد مفيهاش مسافات.", True)
    elif value.count("@") != 1:
        issue("missing_at", "An email address needs exactly one @.",
              "عنوان البريد لازم يكون فيه @ واحدة.", True)
    else:
        local, domain = value.split("@", 1)
        if not local or len(local) > 64:
            issue("bad_local", "The part before @ is invalid.",
                  "الجزء اللي قبل @ مش صالح.", True)
        if local.startswith(".") or local.endswith(".") or ".." in local:
            issue("bad_local_dots", "Dots are misplaced before @.",
                  "النقط في مكان غلط قبل @.", True)
        labels = domain.split(".")
        if len(labels) < 2 or any(not label for label in labels):
            issue("bad_domain", "The domain after @ is invalid.",
                  "النطاق اللي بعد @ مش صالح.", True)
        if domain.startswith("-") or domain.endswith("-"):
            issue("bad_domain_hyphen", "The domain is malformed.",
                  "النطاق شكله مش سليم.", True)
        if domain in _DISPOSABLE_DOMAINS:
            issue("disposable_domain",
                  "Disposable inboxes can lose recovery mail.",
                  "البريد المؤقت ممكن يضيّع رسائل الاسترجاع.", False)
        if local in _ROLE_LOCAL_PARTS:
            issue("role_address",
                  "Role inboxes are often shared with other people.",
                  "بريد الأدوار غالباً بيكون مشترك مع ناس تانية.", False)
        if "+" in local:
            issue("plus_address",
                  "Plus-addressing is fine, but keep the exact address.",
                  "عنوان البلس عادي، بس احتفظ بالعنوان بالظبط.", False)
    blocking = [row for row in issues if row["blocking"]]
    return {
        "valid": not blocking and _looks_like_email(value),
        "normalized": value,
        "masked": mask_email(value),
        "issues": issues,
        "warnings": [row for row in issues if not row["blocking"]],
    }


def email_template_catalog() -> dict:
    """Every template purpose and subject, without any token or link."""
    return {
        "account_tokens": [
            {"purpose": purpose,
             "subject_en": template["subject_en"],
             "subject_ar": template["subject_ar"],
             "single_use": True}
            for purpose, template in sorted(_TEMPLATES.items())
        ],
        "security_notices": [
            {"purpose": purpose,
             "subject_en": notice["subject_en"],
             "subject_ar": notice["subject_ar"],
             "contains_token": False}
            for purpose, notice in sorted(_NOTICES.items())
        ],
        "configured": email_configured(),
        "provider": settings.email_provider.casefold(),
    }


def preview_account_email(purpose: str, to_email: str) -> dict:
    """What would be sent, with a placeholder link instead of a token."""
    if purpose not in _TEMPLATES:
        raise ValueError(f"unknown account email purpose: {purpose}")
    rendered = render_account_email(
        purpose, "https://example.invalid/action?token=REDACTED")
    expiry_en, expiry_ar = _expiry_sentence(purpose)
    return {
        "purpose": purpose,
        "to_masked": mask_email(to_email),
        "subject": rendered["subject"],
        "expiry_en": expiry_en,
        "expiry_ar": expiry_ar,
        "configured": email_configured(),
        "contains_real_token": False,
        "text_chars": len(rendered["text"]),
        "html_chars": len(rendered["html"]),
    }


def classify_provider_status(status_code: int) -> dict:
    """Whether a provider HTTP status is worth retrying, and why."""
    try:
        code = int(status_code)
    except (TypeError, ValueError):
        return {"category": "unknown", "retryable": False,
                "status_code": None}
    if 200 <= code < 300:
        return {"category": "delivered", "retryable": False,
                "status_code": code}
    if code in {401, 403}:
        category, retryable = "provider_auth", False
    elif code == 404:
        category, retryable = "provider_endpoint", False
    elif code == 422:
        category, retryable = "invalid_message", False
    elif code == 429:
        category, retryable = "rate_limited", True
    elif code >= 500:
        category, retryable = "provider_unavailable", True
    elif 400 <= code < 500:
        category, retryable = "invalid_request", False
    else:
        category, retryable = "unexpected", False
    return {"category": category, "retryable": retryable,
            "status_code": code}


def delivery_outcome_label(outcome: str) -> dict:
    """Bilingual label for a stored delivery outcome string."""
    labels = {
        "sent": ("Sent", "اتبعتت"),
        "queued": ("Queued", "في الانتظار"),
        "not_configured": ("Email is not configured",
                           "البريد مش مهيأ"),
        "failed": ("Delivery failed", "فشل الإرسال"),
        "throttled": ("Too many requests", "طلبات كتير"),
    }
    en, ar = labels.get(str(outcome or "").lower(),
                        ("Unknown outcome", "نتيجة مش معروفة"))
    return {"outcome": str(outcome or ""), "label_en": en, "label_ar": ar}
