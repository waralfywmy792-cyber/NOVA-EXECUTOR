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

from sqlalchemy import select
from sqlalchemy.orm import Session

from nova_api.models import AuditEvent, ScanAuthorization, User
from nova_api.services.memory import normalize_text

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
    return {
        "training": {
            "id": "training",
            "name_ar": "وضع تدريب",
            "scope_ar": "للتعلم بس، في مختبر تدريب.",
            "banner_ar": TRAINING_BANNER_AR,
            "is_real_scan": False,
        },
        "real": {
            "id": "real",
            "name_ar": "وضع حقيقي",
            "scope_ar": "للشركات الحقيقية، ولازم إذن مكتوب مسجل قبل أي فحص.",
            "requires_written_permission": True,
            "is_real_scan": True,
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
