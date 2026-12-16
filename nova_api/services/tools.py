"""Tool Registry: every executable tool declares its permission and risk.

Only tools registered here can run. Each tool states its permission, risk
level, and whether human approval is required. Safe local tools run
immediately; outside-world tools are high risk and approval-gated.

Handler implementations live with the surface they belong to (text tools
with the language service, validators with the vault, and so on); shared
limits and argument validation live in nova_api.services.policy. This
module is the single registry that wires handlers to permissions.
"""
from __future__ import annotations

import difflib
import ipaddress
import math
import re
from datetime import date

from nova_api.services.approval import (
    _base64_decode,
    _base64_encode,
    _browser_fetch,
    _calc,
    _csv_to_json,
    _date_add,
    _days_between,
    _echo,
    _extract_links,
    _http_get,
    _json_format,
    _json_validate,
    _length_convert,
    _number_stats,
    _password_strength,
    _random_token,
    _sha256,
    _slugify,
    _temperature,
    _text_stats,
    _url_decode,
    _url_encode,
    _utc_now,
    _uuid_generate,
    _word_frequency,
)
from nova_api.services.data_portability import (
    _csv_stats,
    _csv_to_markdown,
    _frequency_table,
    _json_flatten,
    _json_keys,
    _json_pick,
    _json_schema,
    _json_to_csv,
    _key_value_parse,
    _list_dedupe,
    _markdown_table,
    _pivot_table,
)
from nova_api.services.llm import (
    _arabic_digits_convert,
    _arabic_normalize,
    _arabic_strip_diacritics,
    _case_convert,
    _count_occurrences,
    _dedupe_lines,
    _extract_hashtags_mentions,
    _extract_keywords,
    _extract_numbers,
    _reading_time,
    _replace_text,
    _sort_lines,
    _split_sentences,
    _text_similarity,
)
from nova_api.services.metrics import (
    _base_convert,
    _bmi,
    _cagr,
    _circle_geometry,
    _compound_interest,
    _correlation,
    _descriptive_stats,
    _discount_tax,
    _factorial,
    _fibonacci,
    _fraction_simplify,
    _gcd_lcm,
    _histogram,
    _is_prime,
    _loan_payment,
    _moving_average,
    _percentage,
    _prime_factors,
    _quadratic_roots,
    _random_choice,
    _random_integer,
    _ratio_split,
    _roman_convert,
    _triangle_geometry,
    _weighted_average,
)
from nova_api.services.policy import (
    MAX_ARGS_CHARS,
    MAX_ARGS_DEPTH,
    MAX_ARGS_ITEMS,
    Tool,
    ToolApprovalRequired,
    ToolError,
    _check_json_value,
    _clean,
    _date_arg,
    _integer,
    _number,
    _numbers,
    _text,
    _tool,
)
from nova_api.services.preferences import (
    _add_business_days,
    _age_calculate,
    _angle_convert,
    _area_convert,
    _business_days,
    _calendar_month,
    _color_convert,
    _data_size_convert,
    _date_diff,
    _date_info,
    _date_range,
    _duration_format,
    _energy_convert,
    _format_number,
    _mass_convert,
    _pressure_convert,
    _speed_convert,
    _time_arithmetic,
    _time_convert,
    _timestamp_convert,
    _timezone_convert,
    _volume_convert,
    _week_dates,
    _weekday,
    _wrap_text,
)
from nova_api.services.vault import (
    _validate_domain,
    _validate_email,
    _validate_iban,
    _validate_ip,
    _validate_isbn,
    _validate_mac,
    _validate_phone,
    _validate_url,
    _validate_uuid,
)

# Handlers owned here: Arabic numbers/dates, regression, diffs, validation.
_ONES = ["", "واحد", "اثنان", "ثلاثة", "أربعة", "خمسة", "ستة", "سبعة",
         "ثمانية", "تسعة", "عشرة", "أحد عشر", "اثنا عشر", "ثلاثة عشر",
         "أربعة عشر", "خمسة عشر", "ستة عشر", "سبعة عشر", "ثمانية عشر", "تسعة عشر"]
_TENS = ["", "", "عشرون", "ثلاثون", "أربعون", "خمسون", "ستون", "سبعون", "ثمانون", "تسعون"]
_HUNDREDS = ["", "مئة", "مئتان", "ثلاثمئة", "أربعمئة", "خمسمئة", "ستمئة",
             "سبعمئة", "ثمانمئة", "تسعمئة"]

def _under_1000(number: int) -> str:
    parts = []
    if number >= 100:
        parts.append(_HUNDREDS[number // 100])
        number %= 100
    if number >= 20:
        unit, ten = number % 10, _TENS[number // 10]
        parts.append(f"{_ONES[unit]} و{ten}" if unit else ten)
    elif number:
        parts.append(_ONES[number])
    return " و".join(parts)

def _arabic_number_words(args: dict) -> dict:
    number = _integer(args, "number", minimum=-999_999_999, maximum=999_999_999)
    value, groups = abs(number), []
    for scale, forms in ((1_000_000, ("مليون", "مليونان", "ملايين", "مليون")),
                         (1_000, ("ألف", "ألفان", "آلاف", "ألف"))):
        count, value = divmod(value, scale)
        if count == 1:
            groups.append(forms[0])
        elif count == 2:
            groups.append(forms[1])
        elif 3 <= count <= 10:
            groups.append(f"{_under_1000(count)} {forms[2]}")
        elif count:
            groups.append(f"{_under_1000(count)} {forms[3]}")
    if value:
        groups.append(_under_1000(value))
    words = " و".join(groups) if groups else "صفر"
    digits = str(abs(number)).translate(str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩"))
    return {"number": number, "words": f"سالب {words}" if number < 0 else words,
            "arabic_digits": ("-" if number < 0 else "") + digits}

def _script_detect(args: dict) -> dict:
    text = _text(args)
    counts = {
        "arabic": sum(1 for c in text if "؀" <= c <= "ۿ" and c.isalpha()),
        "latin": sum(1 for c in text if c.isascii() and c.isalpha()),
        "digits": sum(1 for c in text if c.isdigit()),
        "other_letters": sum(1 for c in text if c.isalpha()
                             and not c.isascii() and not "؀" <= c <= "ۿ"),
        "diacritics": sum(1 for c in text if "ً" <= c <= "ٟ" or c == "ٰ"),
        "tatweel": text.count("ـ")}
    letters = counts["arabic"] + counts["latin"] + counts["other_letters"]
    dominant = max(("arabic", "latin", "other_letters"),
                   key=lambda name: counts[name]) if letters else "none"
    direction = ("rtl" if counts["arabic"] > counts["latin"] else
                 "ltr" if counts["latin"] > counts["arabic"] else "mixed")
    percent = lambda n: round(100 * n / letters, 1) if letters else 0.0
    return {**counts, "letters": letters, "dominant_script": dominant,
            "direction": direction, "arabic_percent": percent(counts["arabic"]),
            "latin_percent": percent(counts["latin"])}

_MONTHS_AR = {name: i + 1 for i, name in enumerate(
    ["يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو", "أغسطس",
     "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر"])}
_DATE_RE = re.compile(r"(?P<iso>\d{4}-\d{2}-\d{2})"
                      r"|(?P<dmy>\d{1,2})[/-](?P<dmm>\d{1,2})[/-](?P<dmyy>\d{4})"
                      r"|(?P<ad>\d{1,2})\s+(?P<am>" + "|".join(_MONTHS_AR)
                      + r")\s+(?P<ay>\d{4})")

def _extract_dates(args: dict) -> dict:
    text = _text(args)
    # Digit translation is one-to-one, so match offsets still index `text`.
    normalised = text.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "0123456789" * 2))
    found, seen, invalid = [], set(), 0
    for match in _DATE_RE.finditer(normalised):
        try:
            if match.group("iso"):
                parsed = date.fromisoformat(match.group("iso"))
            elif match.group("dmy"):
                parsed = date(int(match.group("dmyy")), int(match.group("dmm")),
                              int(match.group("dmy")))
            else:
                parsed = date(int(match.group("ay")), _MONTHS_AR[match.group("am")],
                              int(match.group("ad")))
        except ValueError:
            invalid += 1
            continue
        if parsed in seen:
            continue
        seen.add(parsed)
        found.append({"date": parsed.isoformat(),
                      "original": text[match.start():match.end()],
                      "weekday": parsed.strftime("%A")})
        if len(found) >= 100:
            break
    return {"dates": found, "count": len(found), "invalid_ignored": invalid}

_HIJRI_MONTHS = ["محرم", "صفر", "ربيع الأول", "ربيع الآخر", "جمادى الأولى",
                 "جمادى الآخرة", "رجب", "شعبان", "رمضان", "شوال", "ذو القعدة", "ذو الحجة"]

def _hijri_to_jd(year: int, month: int, day: int) -> int:
    return (day + math.ceil(29.5 * (month - 1)) + (year - 1) * 354
            + (3 + 11 * year) // 30 + 1948439)

def _hijri_convert(args: dict) -> dict:
    """Tabular (arithmetic) Hijri calendar; sighting may differ by a day."""
    if "date" in args:
        gregorian = _date_arg(args)
        jd = gregorian.toordinal() + 1721425
        year = (30 * (jd - 1948440)) // 10631 + 1
        month = min(12, math.ceil((jd - (29 + _hijri_to_jd(year, 1, 1))) / 29.5) + 1)
        day = jd - _hijri_to_jd(year, month, 1) + 1
    else:
        year = _integer(args, "year", minimum=1, maximum=3000)
        month = _integer(args, "month", minimum=1, maximum=12)
        leap = (11 * year + 14) % 30 < 11
        month_days = 30 if month % 2 == 1 or (month == 12 and leap) else 29
        day = _integer(args, "day", minimum=1, maximum=month_days)
        gregorian = date.fromordinal(_hijri_to_jd(year, month, day) - 1721425)
    return {"gregorian": gregorian.isoformat(), "weekday": gregorian.strftime("%A"),
            "hijri": {"year": year, "month": month, "day": day,
                      "month_name": _HIJRI_MONTHS[month - 1],
                      "formatted": f"{day} {_HIJRI_MONTHS[month - 1]} {year} هـ"},
            "calendar": "tabular",
            "note": "Arithmetic calendar; moon-sighting dates may differ by one day."}

def _linear_regression(args: dict) -> dict:
    xs, ys = _numbers(args, "x"), _numbers(args, "y")
    if len(xs) != len(ys) or len(xs) < 2:
        raise ToolError("x and y must have the same length (at least 2)")
    mean_x, mean_y = sum(xs) / len(xs), sum(ys) / len(ys)
    sxx = sum((x - mean_x) ** 2 for x in xs)
    if sxx == 0:
        raise ToolError("x values must not all be identical")
    slope = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys)) / sxx
    intercept = mean_y - slope * mean_x
    residuals = [y - (slope * x + intercept) for x, y in zip(xs, ys)]
    syy = sum((y - mean_y) ** 2 for y in ys)
    r_squared = 1 - sum(r * r for r in residuals) / syy if syy else 1.0
    result = {"points": len(xs), "slope": _clean(slope), "intercept": _clean(intercept),
              "r": _clean(math.copysign(math.sqrt(max(r_squared, 0)), slope)),
              "r_squared": _clean(r_squared),
              "mae": _clean(sum(abs(r) for r in residuals) / len(residuals)),
              "rmse": _clean(math.sqrt(sum(r * r for r in residuals) / len(residuals))),
              "max_abs_residual": _clean(max(abs(r) for r in residuals))}
    if "predict_x" in args:
        predict_x = _number(args, "predict_x")
        result["prediction"] = {"x": predict_x, "y": _clean(slope * predict_x + intercept)}
    return result

def _text_diff(args: dict) -> dict:
    left = _text(args, allow_empty=True).splitlines()
    right = _text(args, "other", allow_empty=True).splitlines()
    if len(left) > 2000 or len(right) > 2000:
        raise ToolError("each text is limited to 2000 lines")
    diff = list(difflib.unified_diff(left, right, fromfile="text",
                                     tofile="other", lineterm=""))
    matcher = difflib.SequenceMatcher(None, left, right)
    return {"identical": left == right,
            "added_lines": sum(1 for l in diff if l.startswith("+") and l[:3] != "+++"),
            "removed_lines": sum(1 for l in diff if l.startswith("-") and l[:3] != "---"),
            "unchanged_lines": sum(b.size for b in matcher.get_matching_blocks()),
            "similarity": round(matcher.ratio(), 4), "diff": "\n".join(diff)[:20000]}

def _json_diff(args: dict) -> dict:
    if "left" not in args or "right" not in args:
        raise ToolError("left and right are required")
    left, right = _check_json_value(args["left"]), _check_json_value(args["right"])
    changes: list[dict] = []
    def walk(old, new, path: str) -> None:
        if len(changes) >= 200:
            return
        if isinstance(old, dict) and isinstance(new, dict):
            for key in sorted(set(old) | set(new)):
                child = f"{path}.{key}" if path else key
                if key not in old:
                    changes.append({"path": child, "change": "added", "new": new[key]})
                elif key not in new:
                    changes.append({"path": child, "change": "removed", "old": old[key]})
                else:
                    walk(old[key], new[key], child)
        elif isinstance(old, list) and isinstance(new, list):
            for index in range(max(len(old), len(new))):
                child = f"{path}[{index}]"
                if index >= len(old):
                    changes.append({"path": child, "change": "added", "new": new[index]})
                elif index >= len(new):
                    changes.append({"path": child, "change": "removed", "old": old[index]})
                else:
                    walk(old[index], new[index], child)
        elif type(old) is not type(new) or old != new:
            changes.append({"path": path or "$", "change": "changed",
                            "old": old, "new": new})
    walk(left, right, "")
    counts = {kind: sum(1 for c in changes if c["change"] == kind)
              for kind in ("added", "removed", "changed")}
    return {"identical": not changes, "changes": changes, **counts,
            "truncated": len(changes) >= 200}

def _validate_card(args: dict) -> dict:
    digits = re.sub(r"[\s-]", "", _text(args, "card", max_chars=32))
    if not digits.isdigit() or not 13 <= len(digits) <= 19:
        return {"valid": False, "reason": "must be 13-19 digits",
                "brand": "unknown", "masked": None}
    def luhn_digit(index: int, char: str) -> int:
        value = int(char)
        if index % 2 == 1:
            value = value * 2 - 9 if value > 4 else value * 2
        return value
    total = sum(luhn_digit(i, c) for i, c in enumerate(reversed(digits)))
    prefix2, prefix4 = int(digits[:2]), int(digits[:4])
    brand = ("visa" if digits.startswith("4") else "amex" if prefix2 in (34, 37)
             else "mastercard" if 51 <= prefix2 <= 55 or 2221 <= prefix4 <= 2720
             else "discover" if prefix4 == 6011 or prefix2 == 65 else "unknown")
    length_ok = len(digits) == 15 if brand == "amex" else True
    return {"valid": total % 10 == 0 and length_ok, "brand": brand,
            "last4": digits[-4:], "masked": f"**** **** **** {digits[-4:]}",
            "length": len(digits)}

def _subnet_calc(args: dict) -> dict:
    try:
        network = ipaddress.ip_network(_text(args, "cidr", max_chars=64), strict=False)
    except ValueError as exc:
        raise ToolError(f"invalid CIDR network: {exc}") from exc
    result = {"network": str(network), "version": network.version,
              "prefix_length": network.prefixlen, "netmask": str(network.netmask),
              "total_addresses": str(network.num_addresses),
              "first_address": str(network.network_address),
              "last_address": str(network.broadcast_address),
              "is_private": network.is_private, "is_loopback": network.is_loopback,
              "is_global": network.is_global}
    if network.version == 4:
        roomy = network.prefixlen <= 30
        result.update({"broadcast": str(network.broadcast_address),
                       "usable_hosts": max(network.num_addresses - 2, 0)
                       if roomy else network.num_addresses,
                       "first_usable": str(network.network_address + (1 if roomy else 0)),
                       "last_usable": str(network.broadcast_address - (1 if roomy else 0))})
    if "contains" in args:
        try:
            address = ipaddress.ip_address(_text(args, "contains", max_chars=64))
        except ValueError as exc:
            raise ToolError(f"invalid IP address: {exc}") from exc
        result["contains"] = {"ip": str(address), "inside":
                              address.version == network.version and address in network}
    return result

TOOLS: dict[str, Tool] = {
    tool.name: tool
    for tool in [
        _tool("calc", "Safe arithmetic calculator", "tools.calc", _calc,
              "math", {"expression": "7*6+2"}),
        _tool("text_stats", "Count characters, words, lines and sentences",
              "tools.text", _text_stats, "text", {"text": "سلام بالعالم"}),
        _tool("json_validate", "Validate a JSON document", "tools.json",
              _json_validate, "data", {"json": "{\"a\": 1}"}),
        _tool("sha256", "SHA-256 fingerprint of text", "tools.hash", _sha256,
              "security", {"text": "nova"}),
        _tool("utc_now", "Current UTC time", "tools.time", _utc_now, "date", {}),
        _tool("echo", "Echo text back", "tools.echo", _echo, "text", {"text": "hello"}),
        _tool("slugify", "Turn text into a URL slug", "tools.text", _slugify,
              "text", {"text": "Hello NOVA World!"}),
        _tool("word_frequency", "Most frequent words in text", "tools.text",
              _word_frequency, "text", {"text": "nova nova executor"}),
        _tool("extract_links", "Extract URLs and emails from text",
              "tools.text", _extract_links, "text",
              {"text": "see https://example.com or a@example.com"}),
        _tool("base64_encode", "Encode text as base64", "tools.encoding",
              _base64_encode, "encoding", {"text": "سلام"}),
        _tool("base64_decode", "Decode base64 text", "tools.encoding",
              _base64_decode, "encoding", {"base64": "c2FsYW0="}),
        _tool("url_encode", "Percent-encode text for a URL", "tools.encoding",
              _url_encode, "encoding", {"text": "a b&c"}),
        _tool("url_decode", "Decode percent-encoded text", "tools.encoding",
              _url_decode, "encoding", {"text": "a%20b%26c"}),
        _tool("temperature_convert", "Convert Celsius/Fahrenheit/Kelvin",
              "tools.convert", _temperature, "convert", {"value": 100, "from": "c"}),
        _tool("length_convert", "Convert length units (mm/cm/m/km/in/ft/yd/mi)",
              "tools.convert", _length_convert, "convert", {"value": 1, "from": "km", "to": "m"}),
        _tool("date_add", "Add days to a date", "tools.date", _date_add,
              "date", {"date": "2026-12-16", "days": 9}),
        _tool("days_between", "Days between two dates", "tools.date", _days_between, "date",
              {"start": "2026-12-16", "end": "2026-12-25"}),
        _tool("csv_to_json", "Parse CSV text into rows", "tools.data",
              _csv_to_json, "data", {"csv": "a,b\n1,2"}),
        _tool("json_format", "Pretty-print JSON", "tools.data", _json_format,
              "data", {"json": "{\"b\":2,\"a\":1}"}),
        _tool("uuid_generate", "Generate random UUIDs", "tools.id",
              _uuid_generate, "security", {"count": 2}),
        _tool("password_strength", "Score password strength locally",
              "tools.security", _password_strength, "security",
              {"password": "example-only-password-2026!"}),
        _tool("random_token", "Generate a secure random token",
              "tools.security", _random_token, "security", {"length": 32}),
        _tool("number_stats", "Statistics for a list of numbers", "tools.data",
              _number_stats, "math", {"numbers": [1, 2, 3, 4]}),
        # Arabic / text
        _tool("arabic_normalize", "Normalise Arabic text for search (alef, ya, ta marbuta, hamza)",
              "tools.text", _arabic_normalize, "arabic", {"text": "الإسكندريةُ جميلةٌ"}),
        _tool("arabic_strip_diacritics", "Remove Arabic diacritics (تشكيل) and tatweel (تطويل)",
              "tools.text", _arabic_strip_diacritics, "arabic", {"text": "السَّلَامُ عَلَيْكُم"}),
        _tool("arabic_digits_convert", "Convert between Arabic-Indic, Eastern and Western digits",
              "tools.text", _arabic_digits_convert, "arabic",
              {"text": "سنة ٢٠٢٦", "direction": "to_western"}),
        _tool("extract_hashtags_mentions", "Extract #hashtags and @mentions",
              "tools.text", _extract_hashtags_mentions, "text",
              {"text": "أهلاً @nova #برمجة #python"}),
        _tool("split_sentences", "Split Arabic/English text into sentences",
              "tools.text", _split_sentences, "text",
              {"text": "أهلاً بك. كيف حالك؟ Fine, thanks!"}),
        _tool("reading_time", "Estimate reading time for a text",
              "tools.text", _reading_time, "text", {"text": " ".join(["كلمة"] * 180)}),
        _tool("sort_lines", "Sort lines (natural/numeric aware)",
              "tools.text", _sort_lines, "text",
              {"text": "item10\nitem2\nitem1", "numeric": True}),
        _tool("dedupe_lines", "Remove duplicate lines, keeping first order",
              "tools.text", _dedupe_lines, "text", {"text": "a\nb\na"}),
        _tool("text_similarity", "Compare two texts (Jaccard + sequence ratio)",
              "tools.text", _text_similarity, "text",
              {"text": "the quick fox", "other": "the slow fox"}),
        _tool("count_occurrences", "Count substring occurrences",
              "tools.text", _count_occurrences, "text",
              {"text": "aaaa", "needle": "aa", "overlapping": True}),
        _tool("replace_text", "Replace text with an occurrence count",
              "tools.text", _replace_text, "text",
              {"text": "hello world", "find": "world", "replacement": "nova"}),
        _tool("extract_numbers", "Extract numbers (incl. Arabic digits)",
              "tools.text", _extract_numbers, "text", {"text": "السعر ١٢٣٫٤٥ و ٧"}),
        _tool("case_convert", "Convert case (upper/title/snake/camel/...)",
              "tools.text", _case_convert, "text", {"text": "hello nova world", "mode": "snake"}),
        _tool("wrap_text", "Wrap text to a line width", "tools.text",
              _wrap_text, "text", {"text": "word " * 30, "width": 40}),
        # Data
        _tool("json_flatten", "Flatten nested JSON into dotted keys",
              "tools.data", _json_flatten, "data",
              {"data": {"user": {"name": "nova", "tags": ["a", "b"]}}}),
        _tool("json_keys", "List JSON paths, leaf paths and value types",
              "tools.data", _json_keys, "data", {"data": {"a": [1, {"b": True}]}}),
        _tool("json_pick", "Pick values from JSON by dotted path",
              "tools.data", _json_pick, "data",
              {"data": {"a": {"b": [10, 20]}}, "paths": ["a.b[1]"]}),
        _tool("csv_stats", "Per-column CSV statistics", "tools.data",
              _csv_stats, "data", {"csv": "name,score\na,10\nb,20\nc,"}),
        _tool("markdown_table", "Build a markdown table from rows",
              "tools.data", _markdown_table, "data", {"rows": [{"name": "nova", "score": 10}]}),
        _tool("csv_to_markdown", "Convert CSV text to a markdown table",
              "tools.data", _csv_to_markdown, "data", {"csv": "a,b\n1,2"}),
        _tool("json_to_csv", "Convert a list of objects to CSV",
              "tools.data", _json_to_csv, "data", {"rows": [{"a": 1, "b": 2}, {"a": 3}]}),
        _tool("key_value_parse", "Parse key=value lines into an object",
              "tools.data", _key_value_parse, "data", {"text": "host=example.com\nport=443"}),
        _tool("list_dedupe", "Remove duplicate values from a list",
              "tools.data", _list_dedupe, "data", {"values": [1, 2, 2, 3]}),
        _tool("frequency_table", "Value frequencies and percentages",
              "tools.data", _frequency_table, "data", {"values": ["a", "b", "a"]}),
        # Math / finance
        _tool("percentage", "Percent of / what percent / percent change",
              "tools.math", _percentage, "math",
              {"mode": "percent_change", "old": 80, "new": 100}),
        _tool("compound_interest", "Compound interest with contributions",
              "tools.math", _compound_interest, "finance",
              {"principal": 1000, "annual_rate_percent": 10, "years": 2, "compounds_per_year": 1}),
        _tool("loan_payment", "Monthly loan payment and total interest",
              "tools.math", _loan_payment, "finance",
              {"principal": 12000, "annual_rate_percent": 0, "months": 12}),
        _tool("bmi", "Body mass index and healthy weight range", "tools.math", _bmi, "health",
              {"weight_kg": 70, "height": 175, "height_unit": "cm"}),
        _tool("is_prime", "Test whether a number is prime", "tools.math",
              _is_prime, "math", {"number": 97}),
        _tool("prime_factors", "Prime factorisation", "tools.math",
              _prime_factors, "math", {"number": 360}),
        _tool("gcd_lcm", "Greatest common divisor and least common multiple",
              "tools.math", _gcd_lcm, "math", {"numbers": [12, 18, 30]}),
        _tool("fibonacci", "Fibonacci value or sequence", "tools.math",
              _fibonacci, "math", {"count": 8}),
        _tool("roman_convert", "Convert to/from Roman numerals",
              "tools.math", _roman_convert, "math", {"value": 2026}),
        _tool("base_convert", "Convert integers between bases 2-36",
              "tools.math", _base_convert, "math", {"value": "ff", "from_base": 16, "to_base": 2}),
        _tool("factorial", "Exact factorial", "tools.math", _factorial, "math", {"number": 20}),
        _tool("fraction_simplify", "Simplify a fraction", "tools.math", _fraction_simplify, "math",
              {"numerator": 18, "denominator": 24}),
        _tool("weighted_average", "Weighted average", "tools.math", _weighted_average, "math",
              {"values": [80, 90], "weights": [1, 3]}),
        _tool("quadratic_roots", "Solve a quadratic equation", "tools.math",
              _quadratic_roots, "math", {"a": 1, "b": -5, "c": 6}),
        _tool("circle_geometry", "Circle circumference and area",
              "tools.math", _circle_geometry, "math", {"radius": 7}),
        _tool("triangle_geometry", "Triangle area, angles and kind",
              "tools.math", _triangle_geometry, "math", {"sides": [3, 4, 5]}),
        _tool("discount_tax", "Price after discount and tax", "tools.math",
              _discount_tax, "finance", {"price": 100, "discount_percent": 20, "tax_percent": 14}),
        _tool("ratio_split", "Split an amount by ratios", "tools.math",
              _ratio_split, "math", {"amount": 100, "ratios": [1, 3]}),
        _tool("random_integer", "Secure random integers in a range",
              "tools.random", _random_integer, "math", {"min": 1, "max": 6, "count": 3}),
        _tool("random_choice", "Secure random choice from a list",
              "tools.random", _random_choice, "math", {"values": ["a", "b", "c"]}),
        # Conversions
        _tool("mass_convert", "Convert mass (mg/g/kg/t/oz/lb)",
              "tools.convert", _mass_convert, "convert", {"value": 1, "from": "kg", "to": "lb"}),
        _tool("volume_convert", "Convert volume (ml/l/m3/gal/cup)",
              "tools.convert", _volume_convert, "convert", {"value": 1, "from": "l", "to": "ml"}),
        _tool("area_convert", "Convert area (m2/km2/ha/acre/ft2)",
              "tools.convert", _area_convert, "convert", {"value": 1, "from": "ha", "to": "m2"}),
        _tool("speed_convert", "Convert speed (mps/kmh/mph/knot)",
              "tools.convert", _speed_convert, "convert",
              {"value": 100, "from": "kmh", "to": "mps"}),
        _tool("data_size_convert", "Convert data sizes (byte/kb/mb/kib/mib)",
              "tools.convert", _data_size_convert, "convert",
              {"value": 1, "from": "mib", "to": "byte"}),
        _tool("time_convert", "Convert durations (ms/s/min/h/day/week/year)",
              "tools.convert", _time_convert, "convert", {"value": 2, "from": "h", "to": "min"}),
        _tool("pressure_convert", "Convert pressure (pa/kpa/bar/atm/psi)",
              "tools.convert", _pressure_convert, "convert",
              {"value": 1, "from": "atm", "to": "kpa"}),
        _tool("energy_convert", "Convert energy (j/kj/cal/kcal/wh/kwh)",
              "tools.convert", _energy_convert, "convert", {"value": 1, "from": "kwh", "to": "j"}),
        _tool("angle_convert", "Convert angles (deg/rad/grad/turn)",
              "tools.convert", _angle_convert, "convert",
              {"value": 180, "from": "deg", "to": "rad"}),
        _tool("color_convert", "Convert colours between hex, RGB and HSL",
              "tools.convert", _color_convert, "convert", {"hex": "#FF8000"}),
        # Dates
        _tool("weekday", "Weekday of a date (English and Arabic)",
              "tools.date", _weekday, "date", {"date": "2026-12-16"}),
        _tool("business_days", "Count business days between dates",
              "tools.date", _business_days, "date", {"start": "2026-12-14", "end": "2026-12-20"}),
        _tool("add_business_days", "Add business days to a date",
              "tools.date", _add_business_days, "date", {"date": "2026-12-18", "days": 1}),
        _tool("age_calculate", "Age in years/months/days and next birthday",
              "tools.date", _age_calculate, "date",
              {"birth_date": "2000-06-15", "on_date": "2026-12-16"}),
        _tool("date_info", "Day of year, ISO week, quarter, leap year",
              "tools.date", _date_info, "date", {"date": "2026-12-16"}),
        _tool("date_diff", "Difference between dates in years/months/days",
              "tools.date", _date_diff, "date", {"start": "2024-02-29", "end": "2026-12-16"}),
        _tool("timezone_convert", "Convert a datetime between timezones",
              "tools.date", _timezone_convert, "date",
              {"datetime": "2026-12-16T12:00:00", "from_zone": "Europe/Rome",
               "to_zone": "Africa/Cairo"}),
        _tool("timestamp_convert", "Convert epoch timestamps and datetimes",
              "tools.date", _timestamp_convert, "date", {"timestamp": 0, "zone": "Europe/Rome"}),
        _tool("calendar_month", "Calendar weeks for a month", "tools.date",
              _calendar_month, "date", {"year": 2026, "month": 12}),
        # Validators
        _tool("validate_ip", "Validate an IPv4/IPv6 address",
              "tools.validate", _validate_ip, "validate", {"ip": "192.168.1.1"}),
        _tool("validate_url", "Validate and parse a URL", "tools.validate",
              _validate_url, "validate", {"url": "https://example.com/path"}),
        _tool("validate_email", "Validate email address syntax",
              "tools.validate", _validate_email, "validate", {"email": "user+tag@example.com"}),
        _tool("validate_uuid", "Validate a UUID and report version/variant",
              "tools.validate", _validate_uuid, "validate",
              {"uuid": "550e8400-e29b-41d4-a716-446655440000"}),
        _tool("validate_phone", "Validate E.164 phone number shape",
              "tools.validate", _validate_phone, "validate", {"phone": "+20 100 123 4567"}),
        _tool("validate_mac", "Validate and normalise a MAC address",
              "tools.validate", _validate_mac, "validate", {"mac": "aa-bb-cc-dd-ee-ff"}),
        _tool("validate_iban", "Validate an IBAN (mod-97 checksum)",
              "tools.validate", _validate_iban, "validate",
              {"iban": "DE89 3704 0044 0532 0130 00"}),
        _tool("validate_isbn", "Validate an ISBN-10/ISBN-13 checksum",
              "tools.validate", _validate_isbn, "validate", {"isbn": "978-3-16-148410-0"}),
        _tool("validate_domain", "Validate a domain name (IDNA aware)",
              "tools.validate", _validate_domain, "validate", {"domain": "example.com"}),
        # Arabic numbers/dates, analysis, diffs, network validation
        _tool("arabic_number_words", "Write a number in Arabic words",
              "tools.text", _arabic_number_words, "arabic", {"number": 2026}),
        _tool("script_detect", "Detect Arabic/Latin script mix and direction",
              "tools.text", _script_detect, "arabic", {"text": "مرحبا NOVA 2026"}),
        _tool("extract_dates", "Extract dates (ISO, d/m/Y, Arabic months)",
              "tools.text", _extract_dates, "arabic",
              {"text": "الاجتماع 16 ديسمبر 2026 أو 2026-12-20"}),
        _tool("hijri_convert", "Convert Gregorian <-> tabular Hijri dates",
              "tools.date", _hijri_convert, "date", {"date": "2026-12-16"}),
        _tool("linear_regression", "Least-squares line, correlation, errors",
              "tools.math", _linear_regression, "math",
              {"x": [1, 2, 3], "y": [3, 5, 7], "predict_x": 4}),
        _tool("text_diff", "Line diff between two texts", "tools.text", _text_diff, "text",
              {"text": "a\nb", "other": "a\nc"}),
        _tool("json_diff", "Structural diff between two JSON values",
              "tools.data", _json_diff, "data", {"left": {"a": 1}, "right": {"a": 2, "b": 3}}),
        _tool("validate_card", "Validate a payment card (Luhn, brand, masked)",
              "tools.validate", _validate_card, "validate", {"card": "4242 4242 4242 4242"}),
        _tool("subnet_calc", "IPv4/IPv6 subnet range, hosts and containment",
              "tools.validate", _subnet_calc, "validate",
              {"cidr": "192.168.1.0/24", "contains": "192.168.1.50"}),
        # Statistics, locale, data-shaping and keyword analysis
        _tool("descriptive_stats", "Mean/median/mode, quartiles, outliers",
              "tools.math", _descriptive_stats, "math", {"numbers": [1, 2, 2, 3, 4, 100]}),
        _tool("correlation", "Pearson/Spearman correlation", "tools.math", _correlation, "math",
              {"x": [1, 2, 3, 4], "y": [2, 4, 6, 8]}),
        _tool("moving_average", "Moving average (simple/weighted/exp)",
              "tools.math", _moving_average, "math", {"numbers": [1, 2, 3, 4, 5], "window": 3}),
        _tool("histogram", "Histogram bins with percentages", "tools.math", _histogram, "math",
              {"numbers": [1, 2, 3, 4, 5, 6, 7, 8, 9, 10], "bins": 5}),
        _tool("cagr_growth", "CAGR and projection", "tools.math", _cagr, "finance",
              {"start": 100, "end": 200, "years": 5, "projection_years": 5}),
        _tool("format_number", "Format number for ar/en/it/ru",
              "tools.convert", _format_number, "convert",
              {"value": 1234567.891, "language": "ar"}),
        _tool("duration_format", "Seconds as duration text",
              "tools.convert", _duration_format, "convert", {"seconds": 90061, "language": "ar"}),
        _tool("time_arithmetic", "Add minutes to an HH:MM clock time",
              "tools.date", _time_arithmetic, "date", {"time": "23:30", "minutes": 90}),
        _tool("week_dates", "Week dates containing a date", "tools.date", _week_dates, "date",
              {"date": "2026-12-16", "first_day": "saturday"}),
        _tool("date_range", "Generate a bounded list of dates", "tools.date", _date_range, "date",
              {"start": "2026-12-14", "end": "2026-12-20", "weekdays_only": True}),
        _tool("pivot_table", "Pivot rows by two keys with aggregation",
              "tools.data", _pivot_table, "data", {"rows": [{"city": "Cairo", "kind": "a", "n": 2},
                        {"city": "Rome", "kind": "a", "n": 5}],
               "row_key": "city", "column_key": "kind", "value_key": "n"}),
        _tool("json_schema", "Infer JSON shape and keys", "tools.data", _json_schema, "data",
              {"data": [{"a": 1, "b": "x"}, {"a": 2}]}),
        _tool("extract_keywords", "Rank keywords in a text",
              "tools.text", _extract_keywords, "text",
              {"text": "البرمجة جميلة والبرمجة مفيدة كل يوم"}),
        # Outside world: high risk, approval required.
        Tool("http_get", "Fetch an allowlisted HTTPS URL (approval required)",
             "tools.integration.http_get", "high", True, _http_get,
             "integration", ({"url": "https://example.com"},)), Tool("browser_fetch",
             "Read an approved public page: title, text, links "
             "(approval required)", "tools.browser.fetch", "high", True, _browser_fetch,
             "integration", ({"url": "https://example.com"},)), ]
}

def list_tools() -> list[dict]:
    return [tool.public() for tool in TOOLS.values()]

def _check_args(args: dict) -> None:
    """Bound the whole argument object before any handler sees it."""
    stack = [(args, 0)]
    items = 0
    chars = 0
    while stack:
        value, depth = stack.pop()
        items += 1
        if items > MAX_ARGS_ITEMS or depth > MAX_ARGS_DEPTH:
            raise ToolError("args are too large or nested too deeply")
        if isinstance(value, dict):
            for key, child in value.items():
                if not isinstance(key, str):
                    raise ToolError("args keys must be strings")
                chars += len(key)
                stack.append((child, depth + 1))
        elif isinstance(value, (list, tuple)):
            stack.extend((child, depth + 1) for child in value)
        elif isinstance(value, str):
            chars += len(value)
        elif value is not None and not isinstance(value, (int, float, bool)):
            raise ToolError(f"unsupported argument type: {type(value).__name__}")
        if chars > MAX_ARGS_CHARS:
            raise ToolError("args are too large")

def run_tool(name: str, args: dict, approved: bool = False) -> dict:
    if not isinstance(name, str):
        raise ToolError("tool name must be a string")
    tool = TOOLS.get(name)
    if tool is None:
        raise ToolError(f"unknown tool: {name}")
    if tool.requires_approval and not approved:
        raise ToolApprovalRequired(f"tool {name} requires human approval")
    if not isinstance(args, dict):
        raise ToolError("args must be an object")
    _check_args(args)
    try:
        output = tool.handler(args)
    except ToolError:
        raise
    except (ValueError, OverflowError, ZeroDivisionError) as exc:
        raise ToolError(f"invalid arguments for {name}: {exc}") from exc
    if not isinstance(output, dict):
        raise ToolError(f"tool {name} returned an invalid result")
    return {"tool": tool.name, "permission": tool.permission, "output": output}

def tool_categories() -> list[dict]:
    """Every category with its tool count and approval-gated count."""
    categories: dict[str, dict] = {}
    for tool in TOOLS.values():
        entry = categories.setdefault(tool.category, {
            "category": tool.category, "tools": 0, "requires_approval": 0})
        entry["tools"] += 1
        if tool.requires_approval:
            entry["requires_approval"] += 1
    return [categories[name] for name in sorted(categories)]

def search_tools(query: str = "", category: str | None = None,
                 risk: str | None = None,
                 approval: bool | None = None) -> list[dict]:
    """Filter the registry by text, category, risk and approval need."""
    needle = (query or "").strip().casefold()
    results = []
    for tool in TOOLS.values():
        if category and tool.category != category:
            continue
        if risk and tool.risk != risk:
            continue
        if approval is not None and tool.requires_approval != approval:
            continue
        if needle:
            haystack = " ".join([tool.name, tool.description, tool.permission,
                                 tool.category, tool.risk]).casefold()
            if needle not in haystack:
                continue
        results.append(tool.public())
    return results

def tool_stats() -> dict:
    """Registry totals used by dashboards and health reporting."""
    by_risk: dict[str, int] = {}
    by_permission: dict[str, int] = {}
    for tool in TOOLS.values():
        by_risk[tool.risk] = by_risk.get(tool.risk, 0) + 1
        by_permission[tool.permission] = by_permission.get(tool.permission, 0) + 1
    return {"total": len(TOOLS), "categories": tool_categories(),
            "by_risk": by_risk, "permissions": sorted(by_permission),
            "requires_approval": sum(1 for t in TOOLS.values()
                                     if t.requires_approval)}
