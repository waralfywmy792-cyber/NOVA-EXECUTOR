"""Account email delivery, ready for a real provider.

Password-reset and email-verification tokens are only useful once a real
mail provider is configured (NOVA_EMAIL_PROVIDER=resend plus
NOVA_EMAIL_API_KEY and NOVA_EMAIL_FROM). Without that, delivery raises
EmailNotConfigured and callers must say so honestly instead of pretending
a message was sent. The raw token is only ever placed in the email link;
the database stores its SHA-256 hash.
"""
from __future__ import annotations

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
    link = settings.app_base_url.rstrip("/") + _PATHS[purpose] + raw_token
    body = (
        f"{_SUBJECTS[purpose]}:\n\n{link}\n\n"
        "This link works once and expires soon. "
        "If you did not request it, ignore this email."
    )
    try:
        response = httpx.post(
            "https://api.resend.com/emails",
            headers={"Authorization": f"Bearer {settings.email_api_key}"},
            json={
                "from": settings.email_from,
                "to": [to_email],
                "subject": _SUBJECTS[purpose],
                "text": body,
            },
            timeout=httpx.Timeout(20.0, connect=10.0),
        )
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise EmailDeliveryError("Email provider request failed.") from exc
    return "sent"
