"""Per-user settings with validated values and safe defaults."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.orm import Session

from nova_api.models import User, UserPreference

DEFAULTS = {
    "language": "ar",
    "theme": "dark",
    "timezone": "Europe/Rome",
    "notifications_enabled": True,
    "default_agent": "brain",
    "approval_reminders": True,
}
LANGUAGES = {"ar", "en", "it", "ru"}
THEMES = {"dark", "light", "system"}
AGENTS = {"brain", "research", "coder", "security", "executor",
          "browser", "analyst", "tester", "shadow", "simulator"}


class PreferenceError(ValueError):
    pass


def validate(values: dict) -> dict:
    """Return only known, valid settings; raise on anything invalid."""
    clean = {}
    for key, value in values.items():
        if key not in DEFAULTS:
            raise PreferenceError(f"Unknown setting: {key}")
        if key == "language" and value not in LANGUAGES:
            raise PreferenceError("language must be one of ar, en, it, ru")
        if key == "theme" and value not in THEMES:
            raise PreferenceError("theme must be dark, light or system")
        if key == "default_agent" and value not in AGENTS:
            raise PreferenceError("unknown default agent")
        if key in {"notifications_enabled", "approval_reminders"} \
                and not isinstance(value, bool):
            raise PreferenceError(f"{key} must be true or false")
        if key == "timezone":
            if not isinstance(value, str) or len(value) > 64:
                raise PreferenceError("invalid timezone")
            try:
                ZoneInfo(value)
            except (ZoneInfoNotFoundError, ValueError) as exc:
                raise PreferenceError("invalid timezone") from exc
        clean[key] = value
    return clean


def get_preferences(db: Session, user: User) -> dict:
    row = db.scalar(select(UserPreference).where(UserPreference.user_id == user.id))
    values = dict(DEFAULTS)
    if row is not None and isinstance(row.values, dict):
        values.update({k: v for k, v in row.values.items() if k in DEFAULTS})
    return values


def update_preferences(db: Session, user: User, changes: dict) -> dict:
    clean = validate(changes)
    row = db.scalar(select(UserPreference).where(UserPreference.user_id == user.id))
    merged = get_preferences(db, user)
    merged.update(clean)
    now = datetime.now(timezone.utc)
    if row is None:
        row = UserPreference(user_id=user.id, values=merged, updated_at=now)
        db.add(row)
    else:
        row.values = merged
        row.updated_at = now
    db.commit()
    return merged
