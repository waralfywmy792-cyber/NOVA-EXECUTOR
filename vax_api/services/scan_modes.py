"""Clear separation between training-lab scans and real-company scans.

Training mode is for learning inside a training lab only.  Real mode is
for a real company and is blocked until a written permission record for
that exact target is registered, active, and inside its validity window.
This module never performs a substitute scan and never claims that a
real scan happened.
"""
from __future__ import annotations

from datetime import datetime, timezone
from urllib.parse import urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from vax_api.models import AuditEvent, ScanAuthorization, User
from vax_api.services.memory import normalize_text

TRAINING_BANNER_AR = (
    "ده فحص تدريب، في مختبر تدريب، مش فحص حقيقي."
)
REAL_PERMISSION_REQUIRED_AR = (
    "لا! هات إذن مكتوب الأول. مش هعمل أي فحص لشركة حقيقية من غير "
    "إذن مكتوب مسجل للهدف نفسه، ومش هعمل فحص بديل وأقول إنه حصل."
)


class ScanModeError(ValueError):
    pass


def modes() -> dict:
    """Real mode is the product default; training is a side section."""
    return {
        "default_mode": "real",
        "real": {
            "id": "real",
            "name_ar": "وضع حقيقي",
            "scope_ar": "للشركات الحقيقية، ولازم إذن مكتوب مسجل قبل أي فحص.",
            "requires_written_permission": True,
            "is_real_scan": True,
            "is_default": True,
        },
        "training": {
            "id": "training",
            "name_ar": "وضع تدريب",
            "scope_ar": "للتعلم بس، في مختبر تدريب.",
            "banner_ar": TRAINING_BANNER_AR,
            "is_real_scan": False,
            "is_default": False,
        },
    }


def normalize_target(value: str) -> str:
    raw = (value or "").strip()
    if "://" in raw:
        raw = urlparse(raw).hostname or raw
    return normalize_text(raw).strip(" .:/").casefold()


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def register_authorization(
    db: Session,
    user: User,
    *,
    company_name: str,
    target: str,
    written_permission_reference: str,
    scope: str,
    valid_from: datetime,
    valid_until: datetime,
) -> ScanAuthorization:
    company = company_name.strip()
    normalized_target = normalize_target(target)
    reference = written_permission_reference.strip()
    clean_scope = scope.strip()
    if len(company) < 2:
        raise ScanModeError("اسم الشركة مطلوب لتسجيل الإذن المكتوب.")
    if not normalized_target:
        raise ScanModeError("هدف الفحص مطلوب لتسجيل الإذن المكتوب.")
    if len(reference) < 3:
        raise ScanModeError("مرجع الإذن المكتوب مطلوب.")
    if len(clean_scope) < 3:
        raise ScanModeError("نطاق الإذن المكتوب مطلوب.")
    start, end = _aware(valid_from), _aware(valid_until)
    if end <= start:
        raise ScanModeError("تاريخ انتهاء الإذن لازم يكون بعد تاريخ بدايته.")
    record = ScanAuthorization(
        user_id=user.id,
        company_name=company,
        target=normalized_target,
        written_permission_reference=reference,
        scope=clean_scope,
        status="active",
        valid_from=start,
        valid_until=end,
    )
    db.add(record)
    db.add(AuditEvent(
        user_id=user.id,
        event_type="scan_authorization.registered",
        details={"target": normalized_target, "company_name": company},
    ))
    db.commit()
    db.refresh(record)
    return record


def list_authorizations(db: Session, user: User) -> list[ScanAuthorization]:
    return list(db.scalars(
        select(ScanAuthorization)
        .where(ScanAuthorization.user_id == user.id)
        .order_by(ScanAuthorization.created_at.desc())
    ))


def revoke_authorization(
    db: Session, user: User, authorization_id: str
) -> ScanAuthorization:
    record = db.scalar(select(ScanAuthorization).where(
        ScanAuthorization.id == authorization_id,
        ScanAuthorization.user_id == user.id,
    ))
    if record is None:
        raise ScanModeError("سجل الإذن المكتوب مش موجود.")
    record.status = "revoked"
    record.revoked_at = datetime.now(timezone.utc)
    db.add(AuditEvent(
        user_id=user.id,
        event_type="scan_authorization.revoked",
        details={"target": record.target},
    ))
    db.commit()
    db.refresh(record)
    return record


def find_authorization(
    db: Session, user: User, target: str, *, now: datetime | None = None
) -> ScanAuthorization | None:
    normalized_target = normalize_target(target)
    if not normalized_target:
        return None
    moment = _aware(now or datetime.now(timezone.utc))
    records = db.scalars(select(ScanAuthorization).where(
        ScanAuthorization.user_id == user.id,
        ScanAuthorization.status == "active",
    ))
    for record in records:
        targets = {
            normalize_target(record.target),
            normalize_target(record.company_name),
        }
        if normalized_target not in targets:
            continue
        if _aware(record.valid_from) <= moment <= _aware(record.valid_until):
            return record
    return None


def public_authorization(record: ScanAuthorization) -> dict:
    return {
        "id": record.id,
        "company_name": record.company_name,
        "target": record.target,
        "written_permission_reference": record.written_permission_reference,
        "scope": record.scope,
        "status": record.status,
        "valid_from": _aware(record.valid_from).isoformat(),
        "valid_until": _aware(record.valid_until).isoformat(),
        "created_at": _aware(record.created_at).isoformat(),
        "revoked_at": (
            _aware(record.revoked_at).isoformat() if record.revoked_at else None
        ),
    }


def real_scan_gate(db: Session, user: User, target: str) -> dict:
    """Return the real-mode gate decision without performing any scan."""
    record = find_authorization(db, user, target)
    if record is None:
        db.add(AuditEvent(
            user_id=user.id,
            event_type="real_scan.refused_no_written_permission",
            details={"target": normalize_target(target)},
        ))
        db.commit()
        return {
            "mode": "real",
            "allowed": False,
            "scan_performed": False,
            "reply_ar": REAL_PERMISSION_REQUIRED_AR,
        }
    return {
        "mode": "real",
        "allowed": True,
        "scan_performed": False,
        "authorization": public_authorization(record),
        "reply_ar": (
            "الإذن المكتوب مسجل وساري للهدف ده. ده وضع حقيقي، "
            "ولسه مفيش فحص اتنفذ في الخطوة دي."
        ),
    }


def _header_findings(headers) -> list[dict]:
    """Passive findings from response headers only; no probing."""
    lower = {str(k).lower(): str(v) for k, v in dict(headers).items()}
    checks = [
        ("strict-transport-security", "missing-hsts", "medium",
         "غياب HSTS", "هيدر Strict-Transport-Security مش موجود."),
        ("content-security-policy", "missing-csp", "medium",
         "غياب CSP", "هيدر Content-Security-Policy مش موجود."),
        ("x-content-type-options", "missing-xcto", "low",
         "غياب X-Content-Type-Options", "الهيدر مش موجود."),
        ("referrer-policy", "missing-referrer-policy", "low",
         "غياب Referrer-Policy", "الهيدر مش موجود."),
        ("permissions-policy", "missing-permissions-policy", "low",
         "غياب Permissions-Policy", "الهيدر مش موجود."),
    ]
    findings = [
        {"id": code, "severity": severity, "title_ar": title,
         "detail_ar": detail}
        for header, code, severity, title, detail in checks
        if header not in lower
    ]
    if "x-frame-options" not in lower and "frame-ancestors" not in lower.get(
            "content-security-policy", ""):
        findings.append({
            "id": "missing-clickjacking-protection", "severity": "low",
            "title_ar": "غياب حماية Clickjacking",
            "detail_ar": "مفيش X-Frame-Options ولا frame-ancestors.",
        })
    cookie = lower.get("set-cookie", "")
    if cookie:
        for flag, code in (("secure", "cookie-without-secure"),
                           ("httponly", "cookie-without-httponly"),
                           ("samesite", "cookie-without-samesite")):
            if flag not in cookie.lower():
                findings.append({
                    "id": code, "severity": "medium",
                    "title_ar": f"كوكي من غير {flag}",
                    "detail_ar": "راجع أعلام حماية الكوكي.",
                })
    if "server" in lower:
        findings.append({
            "id": "server-header-disclosure", "severity": "info",
            "title_ar": "هيدر Server ظاهر",
            "detail_ar": "اسم الخادم ظاهر في الرد.",
        })
    return findings


def real_passive_scan(db: Session, user: User, target: str, *,
                      transport=None, resolver=None,
                      allowlist: list[str] | None = None) -> dict:
    """Run one authorized, passive HTTPS header scan.

    Written permission for the exact target is checked first.  That
    registered permission is the per-target allowlist entry; the
    outbound request still has to pass SSRF validation (public IPs
    only, HTTPS only, no redirects).  There is no substitute result.
    """
    gate = real_scan_gate(db, user, target)
    if not gate["allowed"]:
        return {**gate, "findings": []}
    from vax_api.services.integrations import IntegrationError, validate_url

    host = normalize_target(target)
    url = f"https://{host}/"
    try:
        validate_url(url, allowlist if allowlist is not None else [host],
                     resolver)
        with httpx.Client(transport=transport, timeout=10,
                          follow_redirects=False) as client:
            response = client.get(url, headers={
                "User-Agent": "VAX/1.0",
                "Accept": "text/html,*/*;q=0.5",
            })
    except (IntegrationError, httpx.HTTPError) as exc:
        raise ScanModeError(
            "الفحص الحقيقي متعملش: " + str(exc)) from exc
    findings = _header_findings(response.headers)
    db.add(AuditEvent(
        user_id=user.id, event_type="real_scan.passive_completed",
        details={"target": host, "status": response.status_code,
                 "findings": len(findings)},
    ))
    db.commit()
    return {
        "mode": "real", "allowed": True, "scan_performed": True,
        "is_real_scan": True, "target": host,
        "status_code": response.status_code,
        "findings": findings, "findings_count": len(findings),
        "authorization": gate["authorization"],
        "summary_ar": (
            f"فحص حقيقي سلبي اكتمل لـ {host}: "
            f"{len(findings)} ملاحظة من هيدرز الرد."),
    }
