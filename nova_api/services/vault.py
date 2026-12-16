"""Encryption primitives for NOVA VAULT. Persistence and key provisioning remain setup tasks."""
import hashlib
import hmac

from cryptography.fernet import Fernet, InvalidToken

from nova_api.config import settings

# Provider keys are short header-safe strings. Anything larger, or with
# control characters that could smuggle a second HTTP header when the
# key is later sent to a provider, is refused before encryption.
MAX_SECRET_CHARS = 4096
MAX_CIPHERTEXT_CHARS = 16384


class VaultNotConfigured(RuntimeError):
    pass
def _fernet() -> Fernet:
    key = settings.vault_encryption_key
    if not key:
        raise VaultNotConfigured("NOVA_VAULT_ENCRYPTION_KEY is not configured.")
    try:
        return Fernet(key.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise VaultNotConfigured("NOVA_VAULT_ENCRYPTION_KEY must be a valid Fernet key.") from exc


def vault_key_configured() -> bool:
    try:
        _fernet()
    except VaultNotConfigured:
        return False
    return True


def vault_key_fingerprint() -> str | None:
    """Short irreversible id of the configured key, or None.

    Lets an operator confirm *which* key a deployment is using (and
    notice an accidental key swap that would orphan stored secrets)
    without the key itself ever leaving the server.
    """
    key = settings.vault_encryption_key
    if not key or not vault_key_configured():
        return None
    return hashlib.sha256(key.encode("ascii")).hexdigest()[:12]


def secret_value_fingerprint(value: str) -> str:
    """Irreversible fingerprint for duplicate detection between values."""
    return hashlib.sha256((value or "").encode("utf-8")).hexdigest()


def secret_values_match(first: str, second: str) -> bool:
    """Constant-time equality for two candidate secret values."""
    return hmac.compare_digest(
        secret_value_fingerprint(first), secret_value_fingerprint(second))


def encrypt_secret(value: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("Secret cannot be empty.")
    if len(value) > MAX_SECRET_CHARS:
        raise ValueError(
            f"Secret is too large (max {MAX_SECRET_CHARS} characters).")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError(
            "Secret must not contain control characters or newlines.")
    return _fernet().encrypt(value.encode("utf-8")).decode("ascii")
def decrypt_secret(token: str) -> str:
    if not isinstance(token, str) or not token or \
            len(token) > MAX_CIPHERTEXT_CHARS:
        raise ValueError("Stored secret is missing or implausibly large.")
    try:
        return _fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeEncodeError, UnicodeDecodeError) as exc:
        raise ValueError("Secret could not be decrypted; check the vault key.") from exc

from datetime import datetime, timedelta, timezone

# ---------------------------------------------------------------------------
# Vault key age / rotation health. Metadata only: these helpers never see
# or return a secret value, so their output is safe for API responses,
# audit details, and reminder emails.
# ---------------------------------------------------------------------------

ROTATE_AFTER_DAYS = 90
WARN_BEFORE_DAYS = 14


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def secret_age_info(*, created_at: datetime,
                    rotated_at: datetime | None = None,
                    revoked_at: datetime | None = None,
                    is_active: bool = True,
                    now: datetime | None = None,
                    rotate_after_days: int = ROTATE_AFTER_DAYS,
                    warn_before_days: int = WARN_BEFORE_DAYS) -> dict:
    """Age, rotation deadline, and alert level for one stored secret."""
    moment = _as_utc(now or datetime.now(timezone.utc))
    created = _as_utc(created_at)
    last_rotated = _as_utc(rotated_at) if rotated_at else created
    age_days = max(0, (moment - created).days)
    days_since_rotation = max(0, (moment - last_rotated).days)
    rotation_due_at = last_rotated + timedelta(days=rotate_after_days)
    days_until_rotation = (rotation_due_at - moment).days
    if revoked_at is not None or not is_active:
        status, alert = "revoked", "none"
        recommendation_en = "Revoked keys cannot be used; delete the " \
                            "record once you no longer need its history."
        recommendation_ar = "المفاتيح الملغية مش بتشتغل؛ امسح السجل لما " \
                            "متحتاجش تاريخه."
    elif days_until_rotation < 0:
        status, alert = "overdue", "high"
        recommendation_en = "Rotate this key now: it is past the " \
                            f"{rotate_after_days}-day rotation policy."
        recommendation_ar = "دوّر المفتاح ده دلوقتي: عدى سياسة التدوير " \
                            f"({rotate_after_days} يوم)."
    elif days_until_rotation <= warn_before_days:
        status, alert = "due_soon", "medium"
        recommendation_en = "Plan to rotate this key soon; it reaches " \
                            "the rotation policy within " \
                            f"{warn_before_days} days."
        recommendation_ar = "خطط لتدوير المفتاح ده قريب؛ هيوصل لحد " \
                            f"التدوير خلال {warn_before_days} يوم."
    else:
        status, alert = "fresh", "none"
        recommendation_en = "Key is within the rotation policy."
        recommendation_ar = "المفتاح داخل سياسة التدوير."
    return {
        "age_days": age_days,
        "days_since_rotation": days_since_rotation,
        "never_rotated": rotated_at is None,
        "rotation_due_at": rotation_due_at.isoformat(),
        "days_until_rotation": days_until_rotation,
        "rotate_after_days": rotate_after_days,
        "rotation_status": status,
        "alert_level": alert,
        "recommendation_en": recommendation_en,
        "recommendation_ar": recommendation_ar,
    }


def vault_health(secrets: list[dict]) -> dict:
    """Summarise `_public`-style secret metadata into counts and alerts.

    Input rows must already be metadata-only; the summary copies only
    id/provider/label/status fields, never any value-like field.
    """
    counts = {"total": len(secrets), "active": 0, "revoked": 0,
              "fresh": 0, "due_soon": 0, "overdue": 0}
    alerts = []
    for row in secrets:
        status = row.get("rotation_status", "fresh")
        if row.get("is_active"):
            counts["active"] += 1
        if status in counts:
            counts[status] += 1
        if status in ("due_soon", "overdue"):
            alerts.append({
                "id": row.get("id"),
                "provider": row.get("provider"),
                "label": row.get("label"),
                "rotation_status": status,
                "alert_level": row.get("alert_level"),
                "days_since_rotation": row.get("days_since_rotation"),
                "days_until_rotation": row.get("days_until_rotation"),
                "rotation_due_at": row.get("rotation_due_at"),
                "recommendation_en": row.get("recommendation_en"),
                "recommendation_ar": row.get("recommendation_ar"),
            })
    alerts.sort(key=lambda item: item["days_until_rotation"]
                if item["days_until_rotation"] is not None else 0)
    health = ("attention" if counts["overdue"] else
              "watch" if counts["due_soon"] else "healthy")
    return {"health": health, "counts": counts, "alerts": alerts,
            "rotate_after_days": ROTATE_AFTER_DAYS,
            "warn_before_days": WARN_BEFORE_DAYS}


def assess_secret_value(value: str, provider: str = "") -> dict:
    """Shape warnings for a candidate key, without echoing the value.

    Warnings only: the caller decides whether to store. Placeholder and
    test-looking keys are flagged so they are not mistaken for real ones.
    """
    candidate = value or ""
    warnings: list[dict] = []

    def warn(code: str, en: str, ar: str) -> None:
        warnings.append({"code": code, "message_en": en, "message_ar": ar})

    if candidate != candidate.strip():
        warn("surrounding_whitespace",
             "Value has spaces at the start or end; it is stored as sent.",
             "القيمة فيها مسافات في الأول أو الآخر؛ هتتخزن زي ما اتبعتت.")
    if any(char.isspace() for char in candidate.strip()):
        warn("contains_whitespace",
             "Value contains whitespace, which real provider keys "
             "usually do not.",
             "القيمة فيها مسافات، ومفاتيح المزودين الحقيقية عادةً مفيهاش.")
    lowered = candidate.casefold()
    if any(marker in lowered for marker in
           ("sk-test", "test-", "example", "placeholder", "your-", "xxxx",
            "changeme", "dummy", "sample")):
        warn("looks_like_placeholder",
             "Value looks like a test or placeholder key, not a real "
             "provider key.",
             "القيمة شكلها مفتاح تجريبي أو مؤقت، مش مفتاح مزود حقيقي.")
    if provider.startswith("openai") and not candidate.startswith("sk-"):
        warn("unexpected_prefix",
             "OpenAI-style keys usually start with 'sk-'.",
             "مفاتيح OpenAI عادةً بتبدأ بـ 'sk-'.")
    if len(set(candidate)) <= 4 and len(candidate) >= 20:
        warn("low_variety",
             "Value uses very few different characters.",
             "القيمة بتستخدم حروف مختلفة قليلة جداً.")
    if "-----begin" in lowered and "private key-----" in lowered:
        warn("private_key_material",
             "Value looks like a private key block, not a provider "
             "API key; it must not be stored as one.",
             "القيمة شكلها مفتاح خاص كامل، مش مفتاح API لمزود؛ "
             "مينفعش تتخزن كمفتاح مزود.")
    if any(ord(char) < 32 or ord(char) == 127 for char in candidate):
        warn("control_characters",
             "Value contains control characters or newlines.",
             "القيمة فيها حروف تحكم أو أسطر جديدة.")
    # A key minted by a different provider than the one selected will
    # fail at call time in a confusing way; name the mismatch early.
    foreign_prefixes = {
        "sk-ant-": "Anthropic", "ghp_": "GitHub", "github_pat_": "GitHub",
        "AKIA": "AWS", "xoxb-": "Slack", "AIza": "Google",
        "sk_live_": "Stripe", "rk_live_": "Stripe",
    }
    for prefix, owner in foreign_prefixes.items():
        if candidate.startswith(prefix) and \
                not provider.casefold().startswith(owner.casefold()):
            warn("foreign_provider_prefix",
                 f"Value starts with a {owner}-style prefix but the "
                 "selected provider is different.",
                 f"القيمة بتبدأ ببادئة شكل مفاتيح {owner} لكن المزود "
                 "المختار مختلف.")
            break
    if candidate.count(".") == 2 and candidate.startswith("eyJ"):
        warn("looks_like_jwt",
             "Value looks like a short-lived JWT, not a provider key.",
             "القيمة شكلها توكن JWT قصير العمر، مش مفتاح مزود.")
    return {"warnings": warnings, "looks_usable": not any(
        item["code"] in ("contains_whitespace", "low_variety",
                         "private_key_material", "control_characters")
        for item in warnings)}


import ipaddress
import re
import uuid
from urllib.parse import urlparse

from nova_api.services.policy import (
    ToolError,
    _text,
)

# --------------------------------------------------------------------------
# Input validators: bad user input returns valid=false instead of raising.
# Handlers are pure functions over bounded, validated input; the
# registry in nova_api.services.tools wires them to permissions.
# --------------------------------------------------------------------------


def _validate_ip(args: dict) -> dict:
    raw = _text(args, "ip", max_chars=64, strip=True)
    try:
        address = ipaddress.ip_address(raw)
    except ValueError:
        return {"valid": False, "ip": raw, "error": "not a valid IP address"}
    return {"valid": True, "ip": str(address), "version": address.version,
            "compressed": address.compressed, "exploded": address.exploded,
            "is_private": address.is_private, "is_global": address.is_global,
            "is_loopback": address.is_loopback,
            "is_link_local": address.is_link_local,
            "is_multicast": address.is_multicast,
            "is_reserved": address.is_reserved,
            "is_unspecified": address.is_unspecified,
            "reverse_pointer": address.reverse_pointer}


def _validate_url(args: dict) -> dict:
    raw = _text(args, "url", max_chars=2_048, strip=True)
    errors: list[str] = []
    if any(char.isspace() for char in raw):
        errors.append("url contains whitespace")
    try:
        parsed = urlparse(raw)
        port = parsed.port  # raises for an out-of-range/invalid port
    except ValueError:
        return {"valid": False, "url": raw, "errors": ["url cannot be parsed"]}
    allowed = args.get("allowed_schemes", ["http", "https"])
    if not isinstance(allowed, list) or not allowed or \
            not all(isinstance(item, str) for item in allowed):
        raise ToolError("allowed_schemes must be a non-empty list of strings")
    allowed = {item.lower() for item in allowed}
    if parsed.scheme.lower() not in allowed:
        errors.append(f"scheme must be one of: {', '.join(sorted(allowed))}")
    host = parsed.hostname
    if not host:
        errors.append("url has no host")
        host = ""
    is_ip = False
    if host:
        try:
            ipaddress.ip_address(host)
            is_ip = True
        except ValueError:
            try:
                host.encode("idna")
            except (UnicodeError, ValueError):
                errors.append("host is not a valid domain or IP address")
            if "_" in host or ".." in host or host.startswith((".", "-")):
                errors.append("host contains invalid characters")
    safe_url = re.sub(r"(://[^/@:]+):[^/@]*@", r"\1:***@", raw)
    return {"valid": not errors, "url": safe_url, "errors": errors,
            "scheme": parsed.scheme.lower(), "host": host, "port": port,
            "path": parsed.path, "query": parsed.query,
            "fragment": parsed.fragment, "is_ip_host": is_ip,
            "has_credentials": bool(parsed.username or parsed.password)}


def _validate_email(args: dict) -> dict:
    raw = _text(args, "email", max_chars=320, strip=True)
    errors: list[str] = []
    if len(raw) > 254:
        errors.append("email is longer than 254 characters")
    match = re.fullmatch(r"([^@\s]+)@([^@\s]+)", raw)
    if not match:
        return {"valid": False, "email": raw,
                "errors": errors + ["email must contain exactly one @"]}
    local, domain = match.groups()
    if len(local) > 64:
        errors.append("local part is longer than 64 characters")
    if not re.fullmatch(r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~.-]+", local) \
            or local.startswith(".") or local.endswith(".") or ".." in local:
        errors.append("local part contains invalid characters")
    labels = domain.split(".")
    if len(labels) < 2:
        errors.append("domain needs a top-level domain")
    for label in labels:
        if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?",
                            label):
            errors.append(f"invalid domain label: {label}")
            break
    if labels and not re.fullmatch(r"[A-Za-z]{2,63}", labels[-1]):
        errors.append("top-level domain must be at least two letters")
    try:
        ascii_domain = domain.encode("idna").decode("ascii").lower()
    except (UnicodeError, ValueError):
        ascii_domain = domain.lower()
        errors.append("domain cannot be IDNA-encoded")
    return {"valid": not errors, "email": raw, "errors": errors,
            "local": local, "domain": ascii_domain,
            "normalized": f"{local}@{ascii_domain}",
            "plus_tag": local.split("+", 1)[1] if "+" in local else None}


def _validate_uuid(args: dict) -> dict:
    raw = _text(args, "uuid", max_chars=64, strip=True)
    try:
        value = uuid.UUID(raw)
    except (ValueError, AttributeError, TypeError):
        return {"valid": False, "uuid": raw, "error": "not a valid UUID"}
    return {"valid": True, "uuid": str(value), "hex": value.hex,
            "urn": value.urn, "version": value.version,
            "variant": value.variant, "is_nil": value.int == 0}


def _validate_phone(args: dict) -> dict:
    raw = _text(args, "phone", max_chars=32, strip=True)
    cleaned = re.sub(r"[\s\-().]", "", raw)
    valid = bool(re.fullmatch(r"\+[1-9]\d{6,14}", cleaned))
    return {"valid": valid, "phone": raw,
            "normalized_e164": cleaned if valid else None,
            "digits": len(cleaned.lstrip("+")) if cleaned else 0,
            "note": "E.164 shape only; this does not prove the number exists"}


def _validate_mac(args: dict) -> dict:
    raw = _text(args, "mac", max_chars=32, strip=True)
    compact = re.sub(r"[:\-.]", "", raw)
    if not re.fullmatch(r"[0-9a-fA-F]{12}", compact):
        return {"valid": False, "mac": raw,
                "error": "MAC address needs 12 hexadecimal digits"}
    compact = compact.upper()
    normalized = ":".join(compact[i:i + 2] for i in range(0, 12, 2))
    first_octet = int(compact[:2], 16)
    return {"valid": True, "mac": normalized, "oui": normalized[:8],
            "is_multicast": bool(first_octet & 1),
            "is_locally_administered": bool(first_octet & 2),
            "is_broadcast": compact == "F" * 12}


_IBAN_LENGTHS = {"EG": 29, "SA": 24, "AE": 23, "GB": 22, "DE": 22, "FR": 27,
                 "IT": 27, "ES": 24, "NL": 18, "CH": 21, "QA": 29, "KW": 30,
                 "BH": 22, "OM": 23, "JO": 30, "MA": 28, "TN": 24, "DZ": 24}


def _validate_iban(args: dict) -> dict:
    raw = _text(args, "iban", max_chars=64, strip=True)
    compact = re.sub(r"\s+", "", raw).upper()
    errors: list[str] = []
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{11,30}", compact):
        errors.append("IBAN shape is invalid")
    country = compact[:2]
    expected = _IBAN_LENGTHS.get(country)
    if expected is not None and len(compact) != expected:
        errors.append(f"{country} IBANs are {expected} characters")
    if not errors:
        rearranged = compact[4:] + compact[:4]
        numeric = "".join(str(int(char, 36)) if char.isalpha() else char
                          for char in rearranged)
        if int(numeric) % 97 != 1:
            errors.append("IBAN checksum (mod-97) failed")
    return {"valid": not errors, "iban": compact, "errors": errors,
            "country": country if len(compact) >= 2 else None,
            "length": len(compact),
            "formatted": " ".join(compact[i:i + 4]
                                   for i in range(0, len(compact), 4))}


def _validate_isbn(args: dict) -> dict:
    raw = _text(args, "isbn", max_chars=32, strip=True)
    compact = re.sub(r"[\s-]", "", raw).upper()
    if re.fullmatch(r"\d{9}[\dX]", compact):
        total = sum((10 - i) * (10 if char == "X" else int(char))
                    for i, char in enumerate(compact))
        return {"valid": total % 11 == 0, "isbn": compact, "type": "ISBN-10"}
    if re.fullmatch(r"\d{13}", compact):
        total = sum(int(char) * (1 if i % 2 == 0 else 3)
                    for i, char in enumerate(compact))
        prefix_ok = compact.startswith(("978", "979"))
        return {"valid": total % 10 == 0 and prefix_ok, "isbn": compact,
                "type": "ISBN-13"}
    return {"valid": False, "isbn": compact,
            "error": "ISBN must be 10 or 13 characters"}


def _validate_domain(args: dict) -> dict:
    raw = _text(args, "domain", max_chars=320, strip=True).rstrip(".")
    errors: list[str] = []
    if len(raw) > 253:
        errors.append("domain is longer than 253 characters")
    labels = raw.split(".")
    if len(labels) < 2:
        errors.append("domain needs at least two labels")
    for label in labels:
        if not label or len(label) > 63:
            errors.append("each label must be 1-63 characters")
            break
        try:
            ascii_label = label.encode("idna").decode("ascii")
        except (UnicodeError, ValueError):
            errors.append(f"label cannot be IDNA-encoded: {label}")
            break
        if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?",
                            ascii_label):
            errors.append(f"invalid label: {label}")
            break
    try:
        ascii_domain = raw.encode("idna").decode("ascii").lower()
    except (UnicodeError, ValueError):
        ascii_domain = raw.lower()
    return {"valid": not errors, "domain": raw, "errors": errors,
            "ascii_domain": ascii_domain, "labels": labels,
            "tld": labels[-1].lower() if labels else None}


# --------------------------------------------------------------------------
# Label hygiene and the rotation plan: what to rotate, in what order.
# Metadata only, like the age helpers above.
# --------------------------------------------------------------------------

MAX_LABEL_CHARS = 80


def normalize_secret_label(label: str) -> str:
    """Canonical label, or ValueError for one that cannot be trusted.

    Labels are shown in lists, audit details and alerts, so control
    characters and whitespace games (``default `` vs ``default`` as two
    different keys) are folded away here, once.
    """
    if not isinstance(label, str):
        raise ValueError("Label must be text.")
    cleaned = re.sub(r"\s+", " ", label).strip()
    if not cleaned:
        raise ValueError("Label must not be empty.")
    if len(cleaned) > MAX_LABEL_CHARS:
        raise ValueError(f"Label is too long (max {MAX_LABEL_CHARS}).")
    if any(ord(char) < 32 or ord(char) == 127 for char in cleaned):
        raise ValueError("Label must not contain control characters.")
    return cleaned


def rotation_plan(secrets: list[dict]) -> dict:
    """Ordered rotation actions for metadata rows (``_public`` shape).

    Overdue keys first (most overdue at the top), then due-soon; fresh
    and revoked keys need no action and are only counted. The plan is
    what a reminder or dashboard renders, so it carries the deadline
    and the bilingual recommendation, never a value.
    """
    actions = []
    counts = {"rotate_now": 0, "rotate_soon": 0, "no_action": 0}
    for row in secrets:
        status = row.get("rotation_status", "fresh")
        if status == "overdue":
            counts["rotate_now"] += 1
            action = "rotate_now"
        elif status == "due_soon":
            counts["rotate_soon"] += 1
            action = "rotate_soon"
        else:
            counts["no_action"] += 1
            continue
        actions.append({
            "id": row.get("id"),
            "provider": row.get("provider"),
            "label": row.get("label"),
            "action": action,
            "days_until_rotation": row.get("days_until_rotation"),
            "rotation_due_at": row.get("rotation_due_at"),
            "recommendation_en": row.get("recommendation_en"),
            "recommendation_ar": row.get("recommendation_ar"),
        })
    actions.sort(key=lambda item: (
        item["days_until_rotation"]
        if item["days_until_rotation"] is not None else 0))
    return {
        "actions": actions,
        "counts": counts,
        "next_due_at": actions[0]["rotation_due_at"] if actions else None,
        "rotate_after_days": ROTATE_AFTER_DAYS,
        "warn_before_days": WARN_BEFORE_DAYS,
    }
