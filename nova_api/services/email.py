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
