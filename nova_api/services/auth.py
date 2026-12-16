"""Password hashing, signed access tokens, and revocation fingerprints."""
import base64
import hashlib
import hmac
import json
import math
import re
import secrets
import time
from datetime import datetime, timezone

from fastapi import HTTPException, status

from nova_api.config import settings

# scrypt on an unbounded input is a CPU denial-of-service lever, so both
# hashing and verification refuse absurd lengths before doing any work.
MAX_PASSWORD_BYTES = 1024


def hash_password(password: str) -> str:
    if not isinstance(password, str) or \
            len(password.encode("utf-8")) > MAX_PASSWORD_BYTES:
        raise ValueError("Password is too long to hash safely.")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1)
    return "scrypt$" + _b64(salt) + "$" + _b64(digest)

def verify_password(password: str, stored: str) -> bool:
    try:
        if not isinstance(password, str) or not isinstance(stored, str):
            return False
        if len(password.encode("utf-8")) > MAX_PASSWORD_BYTES:
            return False
        algorithm, salt_text, digest_text = stored.split("$", 2)
        if algorithm != "scrypt":
            return False
        salt, expected = _unb64(salt_text), _unb64(digest_text)
        # A stored row with a tiny salt or truncated digest is corrupt or
        # tampered with; never let it verify, however it was produced.
        if len(salt) < 16 or len(expected) != 64:
            return False
        actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1)
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError, AttributeError):
        return False



def _b64(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")

def _unb64(value: str) -> bytes:
    if not isinstance(value, str) or not value or \
            re.fullmatch(r"[A-Za-z0-9_-]+", value) is None:
        raise ValueError("invalid base64url segment")
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))

def _secret() -> bytes:
    if not settings.auth_secret or len(settings.auth_secret) < 32:
        raise HTTPException(status_code=503, detail="Authentication is not configured: set a random NOVA_AUTH_SECRET of at least 32 characters.")
    return settings.auth_secret.encode("utf-8")

# A real scrypt hash of a random throwaway password, computed once. Login
# verifies against it when the account does not exist, so "no such user"
# costs the same time as "wrong password" and cannot be told apart by
# timing the response (account enumeration).
_TIMING_GUARD_HASH = hash_password(secrets.token_urlsafe(32))


def verify_password_with_timing_guard(password: str, stored: str | None) -> bool:
    """Verify, spending equal scrypt time when there is no stored hash."""
    if not stored:
        verify_password(password if isinstance(password, str) else "",
                        _TIMING_GUARD_HASH)
        return False
    return verify_password(password, stored)


def create_access_token_with_jti(user_id: str, token_version: int = 0) -> tuple[str, str, int, int]:
    now = int(time.time())
    jti = secrets.token_hex(16)
    exp = now + settings.auth_token_minutes * 60
    header = _b64(json.dumps({"alg":"HS256","typ":"JWT"}, separators=(",",":")).encode())
    payload = _b64(json.dumps({"sub":user_id,"jti":jti,"ver":token_version,"iat":now,"exp":exp}, separators=(",",":")).encode())
    unsigned = header + "." + payload
    signature = _b64(hmac.new(_secret(), unsigned.encode(), hashlib.sha256).digest())
    return unsigned + "." + signature, jti, now, exp


def create_access_token(user_id: str, token_version: int = 0) -> str:
    return create_access_token_with_jti(user_id, token_version)[0]

MAX_TOKEN_CHARS = 4096
# Even a correctly signed token may not claim an absurd lifetime: a
# leaked signing path or a misconfigured issuer must not mint a token
# that outlives every revocation habit the account has.
MAX_TOKEN_LIFETIME_SECONDS = 30 * 24 * 3600


def _int_claim(claims: dict, name: str) -> int:
    value = claims.get(name)
    # bool is an int subclass; True is not a timestamp or a version.
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"claim {name} must be an integer")
    return value


def read_access_token_claims(token: str) -> dict:
    try:
        if not isinstance(token, str) or not token or \
                len(token) > MAX_TOKEN_CHARS or token.strip() != token:
            raise ValueError("token shape")
        header, payload, signature = token.split(".")
        if not header or not payload or not signature:
            raise ValueError("empty segment")
        unsigned = header + "." + payload
        expected = _b64(hmac.new(_secret(), unsigned.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(signature, expected):
            raise ValueError("signature")
        # The algorithm is pinned: a header asking for anything else
        # (none, RS256 confusion, a different typ) is refused even
        # though the signature already covers the header bytes.
        header_claims = json.loads(_unb64(header))
        if not isinstance(header_claims, dict) or \
                header_claims.get("alg") != "HS256" or \
                header_claims.get("typ") != "JWT" or \
                set(header_claims) != {"alg", "typ"}:
            raise ValueError("header")
        claims = json.loads(_unb64(payload))
        if not isinstance(claims, dict):
            raise ValueError("claims shape")
        subject = claims.get("sub")
        if not isinstance(subject, str) or not subject or \
                len(subject) > 128:
            raise ValueError("subject")
        jti = claims.get("jti")
        if jti is not None and (not isinstance(jti, str) or
                                re.fullmatch(r"[0-9a-f]{32}", jti) is None):
            raise ValueError("jti")
        if "ver" in claims and _int_claim(claims, "ver") < 0:
            raise ValueError("version")
        issued = _int_claim(claims, "iat")
        expires = _int_claim(claims, "exp")
        now = int(time.time())
        if expires <= now:
            raise ValueError("expired")
        # Reject tokens minted implausibly far in the future (clock abuse
        # or a forged payload); 60s of skew covers honest clock drift.
        if issued > now + 60:
            raise ValueError("issued in the future")
        if expires <= issued:
            raise ValueError("expiry before issue")
        if expires - issued > MAX_TOKEN_LIFETIME_SECONDS:
            raise ValueError("lifetime too long")
        return claims
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired access token.") from exc

def access_token_expiry(token: str) -> datetime:
    try:
        payload = token.split(".")[1]
        claims = json.loads(_unb64(payload))
        return datetime.fromtimestamp(int(claims["exp"]), tz=timezone.utc)
    except Exception as exc:
        raise HTTPException(status_code=401, detail="Invalid access token.") from exc

def access_token_fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def read_access_token(token: str) -> str:
    return str(read_access_token_claims(token)["sub"])


# ---------------------------------------------------------------------------
# Password policy: one testable source of truth for registration, password
# reset, and the public strength-check endpoint. Evaluation is pure and
# local: the candidate password is never stored, logged, or echoed back.
# ---------------------------------------------------------------------------

PASSWORD_MIN_LENGTH = 12
PASSWORD_MAX_LENGTH = 128
PASSWORD_MIN_CLASSES = 3
PASSWORD_MIN_SCORE = 50

# Exact-match blocklist (after stripping trailing digits/punctuation), so a
# long passphrase that merely contains one of these words is not rejected.
_COMMON_PASSWORDS = frozenset({
    "password", "passw0rd", "123456", "123456789", "12345678", "qwerty",
    "abc123", "111111", "123123", "admin", "letmein", "welcome", "monkey",
    "dragon", "football", "iloveyou", "sunshine", "master", "shadow",
    "superman", "trustno1", "starwars", "whatever", "freedom", "baseball",
    "login", "princess", "solo", "charlie", "aa123456", "donald", "qwerty123",
    "nova", "novaexecutor", "executor", "changeme", "secret", "default",
})

_KEYBOARD_WALKS = ("qwerty", "asdfgh", "zxcvbn", "qazwsx", "1qaz2wsx",
                   "123456", "abcdef", "654321", "fedcba")

_ISSUE_MESSAGES = {
    "too_short": ("Use at least 12 characters.",
                  "استخدم 12 حرف على الأقل."),
    "too_long": ("Use at most 128 characters.",
                 "استخدم 128 حرف كحد أقصى."),
    "missing_classes": ("Mix at least three of: lowercase, uppercase, "
                        "digits, symbols.",
                        "اخلط 3 أنواع على الأقل: حروف صغيرة وكبيرة وأرقام ورموز."),
    "common_password": ("This password is too common and easy to guess.",
                        "كلمة السر دي شائعة جداً وسهل تخمينها."),
    "contains_email": ("Do not use your email name inside the password.",
                       "متستخدمش اسم بريدك جوه كلمة السر."),
    "contains_app_name": ("Do not use the app name inside the password.",
                          "متستخدمش اسم التطبيق جوه كلمة السر."),
    "repeated_characters": ("Avoid repeating the same character many times.",
                            "تجنّب تكرار نفس الحرف مرات كتير."),
    "sequence": ("Avoid sequences like abc or 1234.",
                 "تجنّب التسلسلات زي abc أو 1234."),
    "keyboard_walk": ("Avoid keyboard patterns like qwerty.",
                      "تجنّب أنماط الكيبورد زي qwerty."),
    "only_digits_or_letters": ("Combine letters with digits or symbols.",
                               "اجمع بين الحروف والأرقام أو الرموز."),
    "low_score": ("Make the password longer and less predictable.",
                  "خلّي كلمة السر أطول وأصعب في التخمين."),
    "whitespace_edges": ("Remove spaces at the start or end.",
                         "شيل المسافات من الأول والآخر."),
}


def password_policy() -> dict:
    """The public rules, safe to show before a user picks a password."""
    return {
        "min_length": PASSWORD_MIN_LENGTH,
        "max_length": PASSWORD_MAX_LENGTH,
        "min_character_classes": PASSWORD_MIN_CLASSES,
        "character_classes": ["lowercase", "uppercase", "digits", "symbols"],
        "min_score": PASSWORD_MIN_SCORE,
        "blocked": ["common passwords", "email name", "app name",
                    "keyboard patterns", "long sequences"],
        "tip_en": "A long passphrase of unrelated words plus digits and a "
                  "symbol beats a short complicated password.",
        "tip_ar": "جملة سر طويلة من كلمات مش مترابطة مع أرقام ورمز "
                  "أقوى من كلمة سر قصيرة ومعقدة.",
    }


def _character_classes(password: str) -> dict:
    return {
        "lowercase": any(char.islower() for char in password),
        "uppercase": any(char.isupper() for char in password),
        "digits": any(char.isdigit() for char in password),
        "symbols": any(not char.isalnum() and not char.isspace()
                       for char in password),
    }


def _longest_run(password: str) -> int:
    longest = current = 1
    for previous, char in zip(password, password[1:]):
        current = current + 1 if char == previous else 1
        longest = max(longest, current)
    return longest if password else 0


def _longest_sequence(password: str) -> int:
    """Longest ascending/descending run such as abcd or 9876."""
    lowered = password.casefold()
    longest = current = 1
    direction = 0
    for previous, char in zip(lowered, lowered[1:]):
        step = ord(char) - ord(previous)
        if step in (1, -1) and previous.isalnum() and char.isalnum():
            current = current + 1 if step == direction else 2
            direction = step
        else:
            current, direction = 1, 0
        longest = max(longest, current)
    return longest if password else 0


def _entropy_bits(password: str, classes: dict) -> float:
    pool = 0
    if classes["lowercase"]:
        pool += 26
    if classes["uppercase"]:
        pool += 26
    if classes["digits"]:
        pool += 10
    if classes["symbols"]:
        pool += 33
    if not pool or not password:
        return 0.0
    bits = len(password) * math.log2(pool)
    # Predictable structure is worth far less than random characters.
    bits -= max(0, _longest_run(password) - 2) * 4
    bits -= max(0, _longest_sequence(password) - 3) * 4
    return round(max(0.0, bits), 1)


def evaluate_password(password: str, email: str | None = None) -> dict:
    """Score a candidate password without storing or returning it."""
    candidate = password or ""
    classes = _character_classes(candidate)
    class_count = sum(classes.values())
    lowered = candidate.casefold()
    core = re.sub(r"[^a-z]", "", lowered)
    stripped_core = re.sub(r"[\d\W_]+$", "", lowered)
    issues: list[str] = []

    if len(candidate) < PASSWORD_MIN_LENGTH:
        issues.append("too_short")
    if len(candidate) > PASSWORD_MAX_LENGTH:
        issues.append("too_long")
    if candidate != candidate.strip():
        issues.append("whitespace_edges")
    if class_count < PASSWORD_MIN_CLASSES:
        issues.append("missing_classes")
    if candidate.isdigit() or candidate.isalpha():
        issues.append("only_digits_or_letters")
    if lowered in _COMMON_PASSWORDS or stripped_core in _COMMON_PASSWORDS \
            or core in _COMMON_PASSWORDS:
        issues.append("common_password")
    if email:
        local = email.split("@", 1)[0].casefold()
        local_core = re.sub(r"[^a-z0-9]", "", local)
        if len(local_core) >= 4 and local_core in re.sub(
                r"[^a-z0-9]", "", lowered):
            issues.append("contains_email")
    if "novaexecutor" in re.sub(r"[^a-z]", "", lowered) or \
            lowered.startswith("nova-") and len(candidate) < 20:
        issues.append("contains_app_name")
    if _longest_run(candidate) >= 4:
        issues.append("repeated_characters")
    if _longest_sequence(candidate) >= 5:
        issues.append("sequence")
    if any(walk in lowered for walk in _KEYBOARD_WALKS) \
            and len(candidate) < 24:
        issues.append("keyboard_walk")

    entropy = _entropy_bits(candidate, classes)
    score = 0
    score += min(40, len(candidate) * 2)          # length dominates
    score += class_count * 10                     # variety
    score += 10 if entropy >= 70 else 5 if entropy >= 50 else 0
    score -= 12 * len([i for i in issues if i not in
                       ("too_short", "missing_classes")])
    if "common_password" in issues:
        score = min(score, 10)
    score = max(0, min(100, score))
    if score < PASSWORD_MIN_SCORE and "low_score" not in issues \
            and not issues:
        issues.append("low_score")

    strength = ("very_weak" if score < 30 else "weak" if score < 50 else
                "fair" if score < 70 else "strong" if score < 90
                else "excellent")
    return {
        "valid": not issues and score >= PASSWORD_MIN_SCORE,
        "score": score,
        "strength": strength,
        "entropy_bits": entropy,
        "length": len(candidate),
        "character_classes": classes,
        "checks": {
            "min_length": len(candidate) >= PASSWORD_MIN_LENGTH,
            "max_length": len(candidate) <= PASSWORD_MAX_LENGTH,
            "enough_classes": class_count >= PASSWORD_MIN_CLASSES,
            "not_common": "common_password" not in issues,
            "no_email_name": "contains_email" not in issues,
            "no_keyboard_walk": "keyboard_walk" not in issues,
            "no_long_sequence": "sequence" not in issues,
        },
        "issues": [{"code": code,
                    "message_en": _ISSUE_MESSAGES[code][0],
                    "message_ar": _ISSUE_MESSAGES[code][1]}
                   for code in issues],
    }


def enforce_password_policy(password: str, email: str | None = None) -> dict:
    """Raise a 422 with actionable issues, or return the evaluation."""
    result = evaluate_password(password, email)
    if not result["valid"]:
        raise HTTPException(status_code=422, detail={
            "message": "Password does not meet the security policy.",
            "issues": result["issues"],
            "score": result["score"],
            "policy": password_policy(),
        })
    return result


def password_hash_needs_upgrade(stored: str) -> bool:
    """True when a stored hash is not in the current scrypt format."""
    parts = (stored or "").split("$")
    if len(parts) != 3 or parts[0] != "scrypt":
        return True
    try:
        return len(_unb64(parts[1])) < 16 or len(_unb64(parts[2])) < 32
    except (ValueError, TypeError):
        return True


# ---------------------------------------------------------------------------
# Device parsing and session risk: explainable signals, no raw IP or
# user-agent is ever returned to clients (only coarse labels and reasons).
# ---------------------------------------------------------------------------

def parse_user_agent(user_agent: str | None) -> dict:
    ua = (user_agent or "").strip()
    lowered = ua.lower()
    if not ua:
        return {"device": "Unknown device", "browser": "Browser",
                "os": "Unknown", "is_mobile": False, "is_bot": False,
                "label": "Unknown device"}
    is_bot = any(marker in lowered for marker in
                 ("bot", "crawler", "spider", "curl/", "wget/",
                  "python-requests", "headless"))
    if "iphone" in lowered:
        device, os_name, mobile = "iPhone", "iOS", True
    elif "ipad" in lowered:
        device, os_name, mobile = "iPad", "iPadOS", True
    elif "android" in lowered:
        device, os_name = "Android", "Android"
        mobile = "mobile" in lowered
    elif "windows" in lowered:
        device, os_name, mobile = "Windows", "Windows", False
    elif "macintosh" in lowered or "mac os" in lowered:
        device, os_name, mobile = "Mac", "macOS", False
    elif "linux" in lowered:
        device, os_name, mobile = "Linux", "Linux", False
    else:
        device, os_name, mobile = "Device", "Unknown", False
    if "edg/" in lowered:
        browser = "Edge"
    elif "opr/" in lowered or "opera" in lowered:
        browser = "Opera"
    elif "chrome" in lowered or "crios" in lowered:
        browser = "Chrome"
    elif "firefox" in lowered or "fxios" in lowered:
        browser = "Firefox"
    elif "safari" in lowered:
        browser = "Safari"
    else:
        browser = "Browser"
    return {"device": device, "browser": browser, "os": os_name,
            "is_mobile": mobile, "is_bot": is_bot,
            "label": f"{device} · {browser}"[:120]}


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def assess_session_risk(*, created_at: datetime, expires_at: datetime,
                        last_seen_at: datetime,
                        revoked_at: datetime | None = None,
                        is_current: bool = False,
                        same_network_as_current: bool | None = None,
                        known_device: bool | None = None,
                        email_verified: bool = True,
                        now: datetime | None = None) -> dict:
    """Explainable 0-100 risk score for one signed-in session.

    Signals are deliberately coarse (age, idleness, network/device
    familiarity, verification) so the result can be shown to the account
    owner without leaking addresses or fingerprints.
    """
    moment = _as_utc(now or datetime.now(timezone.utc))
    created, expires = _as_utc(created_at), _as_utc(expires_at)
    last_seen = _as_utc(last_seen_at)
    reasons: list[dict] = []
    score = 0

    def flag(points: int, code: str, en: str, ar: str) -> None:
        nonlocal score
        score += points
        reasons.append({"code": code, "message_en": en, "message_ar": ar})

    active = revoked_at is None and expires > moment
    if revoked_at is not None:
        flag(0, "revoked", "Session already revoked.",
             "الجلسة دي ملغية أصلاً.")
    elif expires <= moment:
        flag(0, "expired", "Session already expired.",
             "الجلسة دي منتهية أصلاً.")
    age_hours = max(0.0, (moment - created).total_seconds() / 3600)
    idle_hours = max(0.0, (moment - last_seen).total_seconds() / 3600)
    if active and idle_hours >= 24 * 7:
        flag(25, "idle_over_week",
             "Not used for over a week; revoke it if you do not need it.",
             "مش مستخدمة من أكتر من أسبوع؛ الغيها لو مش محتاجها.")
    elif active and idle_hours >= 24:
        flag(10, "idle_over_day", "Not used for over a day.",
             "مش مستخدمة من أكتر من يوم.")
    if active and age_hours >= 24 * 30:
        flag(15, "old_session", "Session is over 30 days old.",
             "الجلسة عمرها أكتر من 30 يوم.")
    if active and same_network_as_current is False and not is_current:
        flag(20, "different_network",
             "Last seen on a different network than this device.",
             "آخر ظهور كان من شبكة مختلفة عن جهازك الحالي.")
    if active and known_device is False:
        flag(20, "new_device", "Device not seen before on this account.",
             "جهاز مش متشاف قبل كده على الحساب ده.")
    if active and not email_verified:
        flag(10, "email_unverified",
             "Account email is not verified yet.",
             "بريد الحساب لسه مش مؤكد.")
    if is_current and active:
        reasons.append({"code": "current_device",
                        "message_en": "This is the device you are using now.",
                        "message_ar": "ده الجهاز اللي بتستخدمه دلوقتي."})
    score = max(0, min(100, score))
    level = ("inactive" if not active else "low" if score < 20 else
             "medium" if score < 45 else "high")
    return {"score": score, "level": level, "active": active,
            "age_hours": round(age_hours, 1),
            "idle_hours": round(idle_hours, 1),
            "expires_in_hours": round(
                max(0.0, (expires - moment).total_seconds() / 3600), 1),
            "reasons": reasons}


# ---------------------------------------------------------------------------
# Login throttling and account-token state: pure decisions the routes
# apply to database counts, so the exact lockout behaviour is testable
# without seeding rows.
# ---------------------------------------------------------------------------

def login_throttle_decision(*, account_failures: int, ip_failures: int,
                            max_failures: int, lockout_minutes: int) -> dict:
    """Whether this sign-in attempt may proceed, and why not.

    Two counters guard two attacks: failures for one account from one
    address (password guessing) and failures from one address across
    accounts (credential stuffing, capped at 4x). The retry delay grows
    with how far past the cap the caller already is, so hammering a
    locked door keeps pushing its own reopening back.
    """
    account_cap = max(1, int(max_failures))
    ip_cap = account_cap * 4
    account_over = max(0, int(account_failures) - account_cap)
    ip_over = max(0, int(ip_failures) - ip_cap)
    blocked = account_failures >= account_cap or ip_failures >= ip_cap
    over = max(account_over, ip_over)
    retry_after = 0
    if blocked:
        retry_after = int(lockout_minutes) * 60 * (1 + min(over, 8))
    reason = None
    if blocked:
        reason = ("account" if account_failures >= account_cap
                  else "network")
    return {
        "blocked": blocked,
        "reason": reason,
        "retry_after_seconds": retry_after,
        "account_failures": int(account_failures),
        "ip_failures": int(ip_failures),
        "account_cap": account_cap,
        "ip_cap": ip_cap,
        "attempts_left": max(0, account_cap - int(account_failures)),
    }


def account_token_state(*, used_at: datetime | None,
                        expires_at: datetime,
                        now: datetime | None = None) -> str:
    """``usable`` / ``used`` / ``expired`` for a reset/verify token.

    Used wins over expired: a consumed link must never look merely old,
    because the response wording for a replayed link differs.
    """
    if used_at is not None:
        return "used"
    moment = _as_utc(now or datetime.now(timezone.utc))
    if _as_utc(expires_at) <= moment:
        return "expired"
    return "usable"


def normalize_email(email: str) -> str:
    """The one canonical form accounts are stored and looked up by."""
    return (email or "").strip().casefold()


def describe_access_token(token: str) -> dict:
    """Safe, non-reversible description of the caller's own token.

    Only a fingerprint prefix and timing metadata: enough for a user to
    tell two sessions apart in support, useless to anyone who sees it.
    """
    claims = read_access_token_claims(token)
    now = int(time.time())
    return {
        "fingerprint_prefix": access_token_fingerprint(token)[:12],
        "session_ref": str(claims.get("jti", ""))[:8] or None,
        "issued_at": datetime.fromtimestamp(
            claims["iat"], tz=timezone.utc).isoformat(),
        "expires_at": datetime.fromtimestamp(
            claims["exp"], tz=timezone.utc).isoformat(),
        "expires_in_seconds": max(0, claims["exp"] - now),
        "token_version": int(claims.get("ver", 0)),
    }


def summarize_session_risks(risks: list[dict]) -> dict:
    """Roll per-session risk dicts into one account-level posture."""
    active = [risk for risk in risks if risk.get("active")]
    levels = {"low": 0, "medium": 0, "high": 0, "inactive": 0}
    for risk in risks:
        level = risk.get("level", "low")
        if level in levels:
            levels[level] += 1
    worst = max((risk.get("score", 0) for risk in active), default=0)
    posture = ("attention" if levels["high"] else
               "watch" if levels["medium"] else "healthy")
    return {
        "total": len(risks),
        "active": len(active),
        "inactive": len(risks) - len(active),
        "by_level": levels,
        "worst_active_score": worst,
        "posture": posture,
    }
