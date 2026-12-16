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

import calendar
import math
import re
import textwrap
from datetime import UTC, date, timedelta

from nova_api.services.approval import _convert
from nova_api.services.policy import (
    ToolError,
    _boolean,
    _choice,
    _clean,
    _date_arg,
    _integer,
    _number,
    _parse_date,
    _parse_datetime,
    _text,
)


def preference_schema() -> dict:
    """Machine-readable description of every setting and its allowed values."""
    return {
        "language": {"default": DEFAULTS["language"],
                     "options": sorted(LANGUAGES)},
        "theme": {"default": DEFAULTS["theme"], "options": sorted(THEMES)},
        "timezone": {"default": DEFAULTS["timezone"], "options": "IANA name"},
        "notifications_enabled": {
            "default": DEFAULTS["notifications_enabled"], "options": [True, False]},
        "default_agent": {"default": DEFAULTS["default_agent"],
                          "options": sorted(AGENTS)},
        "approval_reminders": {
            "default": DEFAULTS["approval_reminders"], "options": [True, False]},
    }


def reset_preferences(db: Session, user: User) -> dict:
    """Restore every setting to its default for this user."""
    row = db.scalar(select(UserPreference).where(UserPreference.user_id == user.id))
    values = dict(DEFAULTS)
    now = datetime.now(timezone.utc)
    if row is None:
        db.add(UserPreference(user_id=user.id, values=values, updated_at=now))
    else:
        row.values = values
        row.updated_at = now
    db.commit()
    return values


def preference_diff(before: dict, after: dict) -> dict:
    """Only the settings whose value actually changed, old and new."""
    return {
        key: {"from": before.get(key), "to": after.get(key)}
        for key in DEFAULTS
        if before.get(key) != after.get(key)
    }

# --------------------------------------------------------------------------
# Unit, colour, date and timezone tools (locale surface).
# Handlers are pure functions over bounded, validated input; the
# registry in nova_api.services.tools wires them to permissions.
# --------------------------------------------------------------------------


_MASS = {"mg": 0.001, "g": 1.0, "kg": 1_000.0, "t": 1_000_000.0,
         "oz": 28.349523125, "lb": 453.59237, "st": 6_350.29318}
_VOLUME = {"ml": 0.001, "l": 1.0, "m3": 1_000.0, "cm3": 0.001,
           "gal_us": 3.785411784, "gal_uk": 4.54609, "cup": 0.2365882365,
           "tbsp": 0.0147867648, "tsp": 0.00492892159, "fl_oz": 0.0295735296}
_AREA = {"mm2": 1e-6, "cm2": 1e-4, "m2": 1.0, "km2": 1e6, "ha": 10_000.0,
         "acre": 4_046.8564224, "ft2": 0.09290304, "in2": 0.00064516,
         "mi2": 2_589_988.110336}
_SPEED = {"mps": 1.0, "kmh": 1 / 3.6, "mph": 0.44704, "knot": 0.514444444,
          "ftps": 0.3048}
_DATA_SIZE = {"bit": 0.125, "byte": 1.0, "kb": 1e3, "mb": 1e6, "gb": 1e9,
              "tb": 1e12, "pb": 1e15, "kib": 1_024.0, "mib": 1_024.0 ** 2,
              "gib": 1_024.0 ** 3, "tib": 1_024.0 ** 4}
_TIME = {"ms": 0.001, "s": 1.0, "min": 60.0, "h": 3_600.0,
         "day": 86_400.0, "week": 604_800.0, "year": 31_557_600.0}
_PRESSURE = {"pa": 1.0, "kpa": 1_000.0, "bar": 100_000.0,
             "atm": 101_325.0, "psi": 6_894.757293168, "mmhg": 133.322387415}
_ENERGY = {"j": 1.0, "kj": 1_000.0, "cal": 4.184, "kcal": 4_184.0,
           "wh": 3_600.0, "kwh": 3_600_000.0}
_ANGLE = {"deg": 1.0, "rad": 180 / math.pi, "grad": 0.9, "turn": 360.0}


def _mass_convert(args: dict) -> dict:
    return _convert(args, _MASS)


def _volume_convert(args: dict) -> dict:
    return _convert(args, _VOLUME)


def _area_convert(args: dict) -> dict:
    return _convert(args, _AREA)


def _speed_convert(args: dict) -> dict:
    return _convert(args, _SPEED)


def _data_size_convert(args: dict) -> dict:
    return _convert(args, _DATA_SIZE)


def _time_convert(args: dict) -> dict:
    return _convert(args, _TIME)


def _pressure_convert(args: dict) -> dict:
    return _convert(args, _PRESSURE)


def _energy_convert(args: dict) -> dict:
    return _convert(args, _ENERGY)


def _angle_convert(args: dict) -> dict:
    return _convert(args, _ANGLE, nonnegative=False)


def _rgb_to_hsl(red: int, green: int, blue: int) -> dict:
    r, g, b = red / 255, green / 255, blue / 255
    high, low = max(r, g, b), min(r, g, b)
    lightness = (high + low) / 2
    if high == low:
        hue = saturation = 0.0
    else:
        delta = high - low
        saturation = delta / (2 - high - low) if lightness > 0.5 \
            else delta / (high + low)
        if high == r:
            hue = ((g - b) / delta) % 6
        elif high == g:
            hue = (b - r) / delta + 2
        else:
            hue = (r - g) / delta + 4
        hue *= 60
    return {"h": _clean(hue), "s": _clean(saturation * 100),
            "l": _clean(lightness * 100)}


def _hsl_to_rgb(hue: float, saturation: float, lightness: float):
    h = (hue % 360) / 360
    s, light = saturation / 100, lightness / 100
    if s == 0:
        grey = round(light * 255)
        return grey, grey, grey

    q = light * (1 + s) if light < 0.5 else light + s - light * s
    p = 2 * light - q

    def convert(offset):
        value = (h + offset) % 1
        if value < 1 / 6:
            return p + (q - p) * 6 * value
        if value < 1 / 2:
            return q
        if value < 2 / 3:
            return p + (q - p) * (2 / 3 - value) * 6
        return p

    return tuple(round(convert(offset) * 255)
                 for offset in (1 / 3, 0, -1 / 3))


def _color_convert(args: dict) -> dict:
    if "hex" in args:
        raw = _text(args, "hex", max_chars=16, strip=True).lstrip("#")
        if re.fullmatch(r"[0-9a-fA-F]{3}", raw):
            raw = "".join(char * 2 for char in raw)
        if not re.fullmatch(r"[0-9a-fA-F]{6}", raw):
            raise ToolError("hex must look like #RRGGBB or #RGB")
        red, green, blue = (int(raw[i:i + 2], 16) for i in (0, 2, 4))
    elif "rgb" in args:
        rgb = args["rgb"]
        if isinstance(rgb, dict):
            values = [_integer(rgb, key, minimum=0, maximum=255)
                      for key in ("r", "g", "b")]
        elif isinstance(rgb, list) and len(rgb) == 3:
            values = [_integer({"v": v}, "v", minimum=0, maximum=255)
                      for v in rgb]
        else:
            raise ToolError("rgb must be [r, g, b] or {r, g, b}")
        red, green, blue = values
    elif "hsl" in args:
        hsl = args["hsl"]
        if isinstance(hsl, dict):
            hue = _number(hsl, "h", minimum=0, maximum=360)
            saturation = _number(hsl, "s", minimum=0, maximum=100)
            lightness = _number(hsl, "l", minimum=0, maximum=100)
        elif isinstance(hsl, list) and len(hsl) == 3:
            hue, saturation, lightness = (
                _number({"v": hsl[0]}, "v", minimum=0, maximum=360),
                _number({"v": hsl[1]}, "v", minimum=0, maximum=100),
                _number({"v": hsl[2]}, "v", minimum=0, maximum=100))
        else:
            raise ToolError("hsl must be [h, s, l] or {h, s, l}")
        red, green, blue = _hsl_to_rgb(hue, saturation, lightness)
    else:
        raise ToolError("pass one of hex, rgb or hsl")
    return {"hex": f"#{red:02X}{green:02X}{blue:02X}",
            "rgb": {"r": red, "g": green, "b": blue},
            "hsl": _rgb_to_hsl(red, green, blue),
            "css_rgb": f"rgb({red}, {green}, {blue})"}


# --------------------------------------------------------------------------
# Date and time tools
# --------------------------------------------------------------------------

_WEEKDAYS_EN = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
                "Saturday", "Sunday")
_WEEKDAYS_AR = ("الاثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة",
                "السبت", "الأحد")
_MONTHS_AR = ("يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو",
              "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر")


def _weekday(args: dict) -> dict:
    day = _date_arg(args)
    return {"date": day.isoformat(), "weekday": _WEEKDAYS_EN[day.weekday()],
            "weekday_arabic": _WEEKDAYS_AR[day.weekday()],
            "iso_weekday": day.isoweekday(),
            "is_weekend_sat_sun": day.weekday() >= 5,
            "is_weekend_fri_sat": day.weekday() in (4, 5)}


def _weekend_days(args: dict) -> set[int]:
    raw = args.get("weekend", [5, 6])
    if not isinstance(raw, list) or len(raw) > 7:
        raise ToolError("weekend must be a list of weekday numbers (0=Mon..6=Sun)")
    days = {_integer({"v": value}, "v", minimum=0, maximum=6) for value in raw}
    if len(days) == 7:
        raise ToolError("weekend cannot cover every day")
    return days


def _holidays(args: dict) -> set[date]:
    raw = args.get("holidays", [])
    if not isinstance(raw, list) or len(raw) > 1_000:
        raise ToolError("holidays must be a list of YYYY-MM-DD dates")
    return {_parse_date(value, "holidays[]") for value in raw}


def _business_days(args: dict) -> dict:
    start, end = _date_arg(args, "start"), _date_arg(args, "end")
    if end < start:
        raise ToolError("end must not be before start")
    total = (end - start).days + 1
    if total > 36_600:
        raise ToolError("date range is too large")
    weekend, holidays = _weekend_days(args), _holidays(args)
    inclusive = _boolean(args, "inclusive", True)
    last = end if inclusive else end - timedelta(days=1)
    business = weekend_count = holiday_count = 0
    current = start
    while current <= last:
        if current in holidays:
            holiday_count += 1
        elif current.weekday() in weekend:
            weekend_count += 1
        else:
            business += 1
        current += timedelta(days=1)
    return {"business_days": business, "total_days": total,
            "weekend_days": weekend_count, "holiday_days": holiday_count,
            "inclusive": inclusive}


def _add_business_days(args: dict) -> dict:
    start = _date_arg(args)
    days = _integer(args, "days", minimum=-10_000, maximum=10_000)
    weekend, holidays = _weekend_days(args), _holidays(args)
    step = 1 if days >= 0 else -1
    remaining, current = abs(days), start
    try:
        while remaining:
            current += timedelta(days=step)
            if current.weekday() not in weekend and current not in holidays:
                remaining -= 1
    except OverflowError as exc:
        raise ToolError("resulting date is out of range") from exc
    return {"date": current.isoformat(),
            "weekday": _WEEKDAYS_EN[current.weekday()]}


def _birthday_in_year(birth: date, year: int) -> date:
    try:
        return birth.replace(year=year)
    except ValueError:  # 29 February in a non-leap year
        return date(year, 2, 28)


def _age_calculate(args: dict) -> dict:
    birth = _date_arg(args, "birth_date")
    on = _date_arg(args, "on_date") if "on_date" in args \
        else datetime.now(UTC).date()
    if birth > on:
        raise ToolError("birth_date must not be in the future")
    years = on.year - birth.year
    if _birthday_in_year(birth, on.year) > on:
        years -= 1
    anchor = _birthday_in_year(birth, birth.year + years)
    months = 0
    while True:
        month_index = anchor.month - 1 + months + 1
        year = anchor.year + month_index // 12
        month = month_index % 12 + 1
        day = min(anchor.day, calendar.monthrange(year, month)[1])
        if date(year, month, day) > on:
            break
        months += 1
    month_index = anchor.month - 1 + months
    year = anchor.year + month_index // 12
    month = month_index % 12 + 1
    day = min(anchor.day, calendar.monthrange(year, month)[1])
    days = (on - date(year, month, day)).days
    next_birthday = _birthday_in_year(birth, on.year)
    if next_birthday < on:
        next_birthday = _birthday_in_year(birth, on.year + 1)
    return {"years": years, "months": months, "days": days,
            "total_days": (on - birth).days,
            "next_birthday": next_birthday.isoformat(),
            "days_until_birthday": (next_birthday - on).days}


def _date_info(args: dict) -> dict:
    day = _date_arg(args)
    iso = day.isocalendar()
    return {"date": day.isoformat(), "weekday": _WEEKDAYS_EN[day.weekday()],
            "weekday_arabic": _WEEKDAYS_AR[day.weekday()],
            "day_of_year": day.timetuple().tm_yday,
            "days_in_month": calendar.monthrange(day.year, day.month)[1],
            "days_in_year": 366 if calendar.isleap(day.year) else 365,
            "is_leap_year": calendar.isleap(day.year),
            "quarter": (day.month - 1) // 3 + 1,
            "month": calendar.month_name[day.month],
            "month_arabic": _MONTHS_AR[day.month - 1],
            "iso_year": iso.year, "iso_week": iso.week,
            "iso_weekday": iso.weekday}


def _date_diff(args: dict) -> dict:
    start, end = _date_arg(args, "start"), _date_arg(args, "end")
    if end < start:
        start, end, sign = end, start, -1
    else:
        sign = 1
    age = _age_calculate({"birth_date": start.isoformat(),
                          "on_date": end.isoformat()})
    return {"years": sign * age["years"], "months": sign * age["months"],
            "days": sign * age["days"],
            "total_days": sign * (end - start).days,
            "total_weeks": _clean(sign * (end - start).days / 7)}


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, KeyError) as exc:
        raise ToolError(f"unknown timezone: {name}") from exc


def _timezone_convert(args: dict) -> dict:
    moment = _parse_datetime(args.get("datetime"))
    from_zone = _text(args, "from_zone", max_chars=64, strip=True) \
        if "from_zone" in args else "UTC"
    to_zone = _text(args, "to_zone", max_chars=64, strip=True)
    source, target = _zone(from_zone), _zone(to_zone)
    ambiguous = nonexistent = False
    if moment.tzinfo is None:
        first = moment.replace(tzinfo=source, fold=0)
        second = moment.replace(tzinfo=source, fold=1)
        ambiguous = first.utcoffset() != second.utcoffset()
        round_trip = first.astimezone(UTC).astimezone(source)
        nonexistent = round_trip.replace(tzinfo=None) != moment
        aware = first
    else:
        aware = moment
    converted = aware.astimezone(target)
    return {"input": aware.isoformat(), "output": converted.isoformat(),
            "from_zone": from_zone, "to_zone": to_zone,
            "utc": aware.astimezone(UTC).isoformat(),
            "offset": converted.strftime("%z"),
            "abbreviation": converted.tzname(),
            "ambiguous_local_time": ambiguous,
            "nonexistent_local_time": nonexistent}


def _timestamp_convert(args: dict) -> dict:
    if "timestamp" in args:
        stamp = _number(args, "timestamp", minimum=-62_167_219_200,
                        maximum=253_402_300_799)
        unit = _choice(args, "unit", {"seconds", "milliseconds"},
                       default="seconds")
        seconds = stamp / 1_000 if unit == "milliseconds" else stamp
        try:
            moment = datetime.fromtimestamp(seconds, tz=UTC)
        except (OverflowError, OSError, ValueError) as exc:
            raise ToolError("timestamp is out of range") from exc
        result = {"utc": moment.isoformat(), "epoch_seconds": _clean(seconds),
                  "epoch_milliseconds": int(seconds * 1_000)}
        if "zone" in args:
            zone_name = _text(args, "zone", max_chars=64, strip=True)
            result["zoned"] = moment.astimezone(_zone(zone_name)).isoformat()
            result["zone"] = zone_name
        return result
    moment = _parse_datetime(args.get("datetime"))
    if moment.tzinfo is None:
        zone_name = _text(args, "zone", max_chars=64, strip=True) \
            if "zone" in args else "UTC"
        moment = moment.replace(tzinfo=_zone(zone_name))
    seconds = moment.timestamp()
    return {"utc": moment.astimezone(UTC).isoformat(),
            "epoch_seconds": _clean(seconds),
            "epoch_milliseconds": int(seconds * 1_000)}


def _calendar_month(args: dict) -> dict:
    year = _integer(args, "year", minimum=1, maximum=9_999)
    month = _integer(args, "month", minimum=1, maximum=12)
    first_weekday = _integer(args, "first_weekday", default=0,
                             minimum=0, maximum=6)
    weeks = calendar.Calendar(firstweekday=first_weekday).monthdayscalendar(
        year, month)
    return {"year": year, "month": month,
            "month_name": calendar.month_name[month],
            "month_arabic": _MONTHS_AR[month - 1],
            "days_in_month": calendar.monthrange(year, month)[1],
            "weeks": weeks}


def _wrap_text(args: dict) -> dict:
    text = _text(args)
    width = _integer(args, "width", default=80, minimum=10, maximum=200)
    wrapped = textwrap.fill(text, width=width, break_long_words=False,
                            break_on_hyphens=False)
    return {"text": wrapped, "lines": wrapped.count("\n") + 1 if wrapped else 0}
