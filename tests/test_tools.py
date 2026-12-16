"""Tool Registry: permissions, safe execution, and audit-backed endpoints."""
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from nova_api.config import settings
from nova_api.db import initialize_database
from nova_api.main import app
from nova_api.services.tools import ToolError, list_tools, run_tool

settings.auth_secret = "test-only-secret-that-is-long-enough-123456"
initialize_database()
client = TestClient(app)

def _headers():
    response = client.post("/v1/auth/register", json={
        "email": f"{uuid4().hex}@example.com",
        "password": "NOVA-test-password-2026!",
    })
    assert response.status_code == 201
    return {"Authorization": "Bearer " + response.json()["access_token"]}

def test_registry_declares_permission_and_risk():
    tools = list_tools()
    assert {t["name"] for t in tools} >= {"calc", "text_stats", "json_validate"}
    assert all(t["permission"] and t["risk"] in {"low", "medium", "high"} for t in tools)

def test_calc_answers_correctly():
    assert run_tool("calc", {"expression": "7*6+2"})["output"]["result"] == 44

def test_calc_refuses_code_execution():
    with pytest.raises(ToolError):
        run_tool("calc", {"expression": "__import__('os').system('id')"})

def test_unknown_tool_is_refused():
    with pytest.raises(ToolError):
        run_tool("shell", {"command": "id"})

def test_tools_endpoint_requires_login_and_runs():
    assert client.get("/v1/tools").status_code == 401
    headers = _headers()
    listed = client.get("/v1/tools", headers=headers)
    assert listed.status_code == 200
    ran = client.post(
        "/v1/tools/calc/run",
        json={"args": {"expression": "2+3*4"}},
        headers=headers,
    )
    assert ran.status_code == 200
    assert ran.json()["output"]["result"] == 14

def test_expanded_tools_answer_correctly():
    assert run_tool("slugify", {"text": "Hello NOVA World!"})["output"]["slug"] == "hello-nova-world"
    assert run_tool("temperature_convert", {"value": 100, "from": "c"})["output"]["fahrenheit"] == 212.0
    assert run_tool("days_between", {"start": "2026-12-16", "end": "2026-12-25"})["output"]["days"] == 9
    stats = run_tool("number_stats", {"numbers": [1, 2, 3, 4]})["output"]
    assert stats["mean"] == 2.5 and stats["median"] == 2.5
    encoded = run_tool("base64_encode", {"text": "سلام"})["output"]["base64"]
    assert run_tool("base64_decode", {"base64": encoded})["output"]["text"] == "سلام"
    assert run_tool("csv_to_json", {"csv": "a,b\n1,2"})["output"]["rows"] == [{"a": "1", "b": "2"}]


def out(name, args):
    return run_tool(name, args)["output"]

def test_registry_metadata_categories_examples_and_approval():
    tools = list_tools()
    assert len(tools) >= 90
    assert all(t["category"] and t["examples"] for t in tools)
    assert all(isinstance(t["examples"][0], dict) for t in tools)
    high = [t for t in tools if t["risk"] == "high"]
    assert {t["name"] for t in high} == {"http_get", "browser_fetch"}
    assert all(t["requires_approval"] for t in high)
    for tool in high:
        with pytest.raises(ToolError):
            run_tool(tool["name"], tool["examples"][0])
    # Every declared low-risk example is real and must actually run.
    for tool in tools:
        if not tool["requires_approval"]:
            assert isinstance(out(tool["name"], dict(tool["examples"][0])), dict)
    # Mutating the public copy must not mutate the registry.
    tools[0]["examples"][0]["expression"] = "broken"
    assert list_tools()[0]["examples"][0]["expression"] != "broken"

def test_arabic_text_tools():
    assert out("arabic_normalize", {"text": "الإسكندريةُ جميلةٌ"})["text"] \
        == "الاسكندريه جميله"
    assert out("arabic_normalize", {
        "text": "مدرسة", "normalize_ta_marbuta": False})["text"] == "مدرسة"
    stripped = out("arabic_strip_diacritics", {"text": "السَّلَامُ"})
    assert stripped == {"text": "السلام", "removed_diacritics": 4,
                        "removed_tatweel": 0}
    assert out("arabic_strip_diacritics", {"text": "الســلام"})[
        "removed_tatweel"] == 2
    assert out("arabic_digits_convert", {"text": "سنة ٢٠٢٦"})["text"] \
        == "سنة 2026"
    assert out("arabic_digits_convert", {
        "text": "2026", "direction": "to_arabic"})["text"] == "٢٠٢٦"
    assert out("arabic_digits_convert", {
        "text": "۲۰۲۶", "direction": "to_arabic"})["text"] == "٢٠٢٦"
    assert out("arabic_digits_convert", {
        "text": "2026", "direction": "to_eastern"})["text"] == "۲۰۲۶"
    tags = out("extract_hashtags_mentions",
               {"text": "mail a@example.com @nova #برمجة #python #python"})
    assert tags["hashtags"] == ["برمجة", "python"]
    assert tags["mentions"] == ["nova"]
    sentences = out("split_sentences", {
        "text": "Dr. Smith paid 3.14 dollars. أهلاً بك؟ Fine!"})
    assert sentences["sentences"] == [
        "Dr. Smith paid 3.14 dollars.", "أهلاً بك؟", "Fine!"]
    reading = out("reading_time", {"text": " ".join(["كلمة"] * 180)})
    assert reading["language"] == "arabic"
    assert reading["seconds"] == 60 and reading["formatted"] == "1:00"

def test_general_text_tools():
    assert out("sort_lines", {"text": "item10\nitem2\nitem1",
                              "numeric": True})["lines"] == [
        "item1", "item2", "item10"]
    assert out("sort_lines", {"text": "b\na\nb", "unique": True,
                              "reverse": True})["lines"] == ["b", "a"]
    deduped = out("dedupe_lines", {"text": " A\na\nB\n\nb "})
    assert deduped["lines"] == ["A", "B"] and deduped["removed"] == 3
    same = out("text_similarity", {"text": "the quick fox",
                                   "other": "the quick fox"})
    assert same["jaccard"] == 1.0 and same["sequence_ratio"] == 1.0
    different = out("text_similarity", {"text": "alpha beta",
                                        "other": "gamma delta"})
    assert different["jaccard"] == 0.0 and different["common_words"] == []
    assert out("count_occurrences", {"text": "aaaa", "needle": "aa",
                                     "overlapping": True})["count"] == 3
    assert out("count_occurrences", {"text": "aaaa", "needle": "aa"})[
        "count"] == 2
    replaced = out("replace_text", {"text": "a-a-a", "find": "a",
                                    "replacement": "b", "count": 2})
    assert replaced == {"text": "b-b-a", "replaced": 2}
    assert out("extract_numbers", {"text": "السعر ١٢٣٫٤٥ و 1,000 و -7"})[
        "numbers"] == [123.45, 1000, -7]
    wrapped = out("wrap_text", {"text": "one two three four five",
                                "width": 10})
    assert all(len(line) <= 10 for line in wrapped["text"].splitlines())

@pytest.mark.parametrize("mode,expected", [
    ("upper", "HELLO NOVA"), ("lower", "hello nova"),
    ("title", "Hello Nova"), ("snake", "hello_nova"),
    ("kebab", "hello-nova"), ("camel", "helloNova"),
    ("pascal", "HelloNova"),
])
def test_case_convert_modes(mode, expected):
    assert out("case_convert", {"text": "hello nova", "mode": mode})["text"] \
        == expected

def test_data_tools():
    flat = out("json_flatten", {"data": {"a": {"x": 1, "y": [2, 3]}, "b": None}})
    assert flat["flat"] == {"a.x": 1, "a.y.0": 2, "a.y.1": 3, "b": None}
    keys = out("json_keys", {"data": {"a": [1, {"b": True}]}})
    assert "$.a" in keys["paths"] and "$.a[1].b" in keys["leaf_paths"]
    assert keys["types"]["bool"] == 1
    picked = out("json_pick", {"data": {"a": {"b": [10, 20]}},
                               "paths": ["a.b[1]", "a.missing"]})
    assert picked == {"values": {"a.b[1]": 20}, "missing": ["a.missing"]}
    stats = out("csv_stats", {"csv": "name,score\na,10\nb,20\nc,"})
    assert stats["rows"] == 3
    assert stats["columns"]["score"]["missing"] == 1
    assert stats["columns"]["score"]["numeric"]["mean"] == 15.0
    table = out("markdown_table", {
        "rows": [{"name": "a|b", "score": 10}, {"name": "c", "score": 2}],
        "alignments": ["left", "right"]})
    assert "a\\|b" in table["markdown"] and "---:" in table["markdown"]
    assert out("csv_to_markdown", {"csv": "a,b\n1,2"})["markdown"] \
        .splitlines()[2] == "| 1 | 2 |"
    assert out("json_to_csv", {"rows": [{"a": 1, "b": 2}, {"a": 3}]})["csv"] \
        == "a,b\n1,2\n3,\n"
    parsed = out("key_value_parse", {
        "text": "# comment\nhost=example.com\nport: 443\nhost=other",
        "on_duplicate": "list"})
    assert parsed["values"] == {"host": ["example.com", "other"],
                                "port": "443"}
    assert out("list_dedupe", {"values": [1, [2], 1, [2], "a"]})["values"] \
        == [1, [2], "a"]
    frequency = out("frequency_table", {"values": ["a", "b", "a", "a"]})
    assert frequency["table"][0] == {"value": "a", "count": 3, "percent": 75.0}

def test_math_and_finance_tools():
    assert out("percentage", {"mode": "percent_of", "value": 200,
                              "percent": 15})["result"] == 30.0
    assert out("percentage", {"mode": "what_percent", "part": 30,
                              "total": 200})["result"] == 15.0
    assert out("percentage", {"mode": "percent_change", "old": 80,
                              "new": 100})["result"] == 25.0
    assert out("percentage", {"mode": "decrease", "value": 200,
                              "percent": 25})["result"] == 150.0
    compound = out("compound_interest", {
        "principal": 1000, "annual_rate_percent": 10, "years": 2,
        "compounds_per_year": 1})
    assert compound["future_value"] == pytest.approx(1210.0)
    assert compound["interest"] == pytest.approx(210.0)
    loan = out("loan_payment", {"principal": 12000,
                                "annual_rate_percent": 0, "months": 12})
    assert loan["monthly_payment"] == 1000.0
    assert loan["total_interest"] == 0.0
    interest_loan = out("loan_payment", {
        "principal": 100000, "annual_rate_percent": 6, "years": 30})
    assert interest_loan["monthly_payment"] == pytest.approx(599.55, abs=0.01)
    bmi = out("bmi", {"weight_kg": 70, "height": 175, "height_unit": "cm"})
    assert bmi["bmi"] == pytest.approx(22.857, abs=0.001)
    assert bmi["category"] == "healthy" and bmi["category_arabic"] == "وزن صحي"
    assert out("is_prime", {"number": 97})["is_prime"] is True
    assert out("is_prime", {"number": 91})["is_prime"] is False
    assert out("is_prime", {"number": 1})["is_prime"] is False
    assert out("prime_factors", {"number": 360})["factors"] == [
        {"prime": 2, "exponent": 3}, {"prime": 3, "exponent": 2},
        {"prime": 5, "exponent": 1}]
    assert out("gcd_lcm", {"numbers": [12, 18, 30]})["gcd"] == 6
    assert out("gcd_lcm", {"numbers": [12, 18, 30]})["lcm"] == 180
    assert out("fibonacci", {"count": 8})["sequence"] == [
        0, 1, 1, 2, 3, 5, 8, 13]
    assert out("fibonacci", {"n": 50})["value"] == 12586269025
    assert out("roman_convert", {"value": 2026})["roman"] == "MMXXVI"
    assert out("roman_convert", {"roman": "MMXXVI"})["value"] == 2026
    assert out("base_convert", {"value": "ff", "from_base": 16,
                                "to_base": 2})["value"] == "11111111"
    assert out("base_convert", {"value": -10, "to_base": 16})["value"] == "-A"
    assert out("factorial", {"number": 20})["factorial"] == "2432902008176640000"
    fraction = out("fraction_simplify", {"numerator": 18, "denominator": 24})
    assert fraction["fraction"] == "3/4" and fraction["decimal"] == 0.75
    assert out("weighted_average", {"values": [80, 90],
                                    "weights": [1, 3]})["weighted_average"] == 87.5
    roots = out("quadratic_roots", {"a": 1, "b": -5, "c": 6})
    assert roots["roots"] == [2.0, 3.0]
    assert out("quadratic_roots", {"a": 1, "b": 0, "c": 1})["kind"] == "complex"
    circle = out("circle_geometry", {"radius": 7})
    assert circle["area"] == pytest.approx(153.938, abs=0.001)
    triangle = out("triangle_geometry", {"sides": [3, 4, 5]})
    assert triangle["area"] == 6.0 and triangle["right_angled"] is True
    assert sum(triangle["angles_degrees"]) == pytest.approx(180.0)
    discount = out("discount_tax", {"price": 100, "discount_percent": 20,
                                    "tax_percent": 14})
    assert discount["final"] == pytest.approx(91.2)
    assert out("ratio_split", {"amount": 100, "ratios": [1, 3]})["parts"] \
        == [25.0, 75.0]
    dice = out("random_integer", {"min": 1, "max": 6, "count": 20})
    assert all(1 <= value <= 6 for value in dice["values"])
    chosen = out("random_choice", {"values": ["a", "b", "c"], "count": 3,
                                   "replace": False})
    assert sorted(chosen["choices"]) == ["a", "b", "c"]

@pytest.mark.parametrize("tool,value,source,target,expected", [
    ("mass_convert", 1, "kg", "g", 1000.0),
    ("mass_convert", 1, "lb", "kg", 0.45359237),
    ("volume_convert", 1, "l", "ml", 1000.0),
    ("volume_convert", 1, "gal_us", "l", 3.785411784),
    ("area_convert", 1, "ha", "m2", 10000.0),
    ("area_convert", 1, "acre", "m2", 4046.8564224),
    ("speed_convert", 36, "kmh", "mps", 10.0),
    ("data_size_convert", 1, "mib", "byte", 1048576.0),
    ("data_size_convert", 1, "mb", "kb", 1000.0),
    ("time_convert", 2, "h", "min", 120.0),
    ("pressure_convert", 1, "atm", "kpa", 101.325),
    ("energy_convert", 1, "kwh", "j", 3600000.0),
    ("angle_convert", 180, "deg", "rad", 3.1415926536),
    ("length_convert", 1, "yd", "ft", 3.0),
])
def test_unit_conversions(tool, value, source, target, expected):
    result = out(tool, {"value": value, "from": source, "to": target})
    assert result["result"] == pytest.approx(expected)
    assert result["from"] == source and result["to"] == target

def test_color_convert_round_trips():
    color = out("color_convert", {"hex": "#FF8000"})
    assert color["rgb"] == {"r": 255, "g": 128, "b": 0}
    assert color["hsl"]["s"] == 100.0 and color["hsl"]["l"] == 50.0
    assert out("color_convert", {"rgb": [255, 128, 0]})["hex"] == "#FF8000"
    assert out("color_convert", {"hsl": [30, 100, 50]})["hex"] == "#FF8000"
    assert out("color_convert", {"hex": "#f80"})["hex"] == "#FF8800"
    grey = out("color_convert", {"hex": "#808080"})
    assert grey["hsl"]["s"] == 0.0

def test_date_tools():
    weekday = out("weekday", {"date": "2026-12-16"})
    assert weekday["weekday"] == "Wednesday"
    assert weekday["weekday_arabic"] == "الأربعاء"
    assert weekday["iso_weekday"] == 3
    # Mon 2026-12-14 .. Sun 2026-12-20
    assert out("business_days", {"start": "2026-12-14",
                                 "end": "2026-12-20"})["business_days"] == 5
    assert out("business_days", {
        "start": "2026-12-14", "end": "2026-12-20", "weekend": [4, 5],
    })["business_days"] == 5
    assert out("business_days", {
        "start": "2026-12-14", "end": "2026-12-20",
        "holidays": ["2026-12-16"]})["business_days"] == 4
    assert out("add_business_days", {"date": "2026-12-18", "days": 1})["date"] \
        == "2026-12-21"  # Friday -> Monday
    assert out("add_business_days", {"date": "2026-12-21", "days": -1})["date"] \
        == "2026-12-18"
    age = out("age_calculate", {"birth_date": "2000-06-15",
                                "on_date": "2026-12-16"})
    assert (age["years"], age["months"], age["days"]) == (26, 6, 1)
    leap_age = out("age_calculate", {"birth_date": "2024-02-29",
                                     "on_date": "2025-02-28"})
    assert leap_age["years"] == 1
    info = out("date_info", {"date": "2024-02-29"})
    assert info["is_leap_year"] is True and info["day_of_year"] == 60
    assert info["quarter"] == 1 and info["month_arabic"] == "فبراير"
    diff = out("date_diff", {"start": "2026-12-16", "end": "2026-12-25"})
    assert diff["total_days"] == 9
    assert out("date_diff", {"start": "2026-12-25",
                             "end": "2026-12-16"})["total_days"] == -9
    calendar_month = out("calendar_month", {"year": 2026, "month": 12})
    assert calendar_month["days_in_month"] == 31
    assert 31 in [day for week in calendar_month["weeks"] for day in week]

def test_timezone_and_timestamp_tools():
    converted = out("timezone_convert", {
        "datetime": "2026-12-16T12:00:00", "from_zone": "Europe/Rome",
        "to_zone": "Africa/Cairo"})
    assert converted["output"] == "2026-12-16T13:00:00+02:00"
    assert converted["utc"] == "2026-12-16T11:00:00+00:00"
    ambiguous = out("timezone_convert", {
        "datetime": "2026-10-25T02:30:00", "from_zone": "Europe/Rome",
        "to_zone": "UTC"})
    assert ambiguous["ambiguous_local_time"] is True
    nonexistent = out("timezone_convert", {
        "datetime": "2026-03-29T02:30:00", "from_zone": "Europe/Rome",
        "to_zone": "UTC"})
    assert nonexistent["nonexistent_local_time"] is True
    stamp = out("timestamp_convert", {"timestamp": 0, "zone": "Europe/Rome"})
    assert stamp["utc"] == "1970-01-01T00:00:00+00:00"
    assert stamp["zoned"] == "1970-01-01T01:00:00+01:00"
    back = out("timestamp_convert", {"datetime": "1970-01-01T01:00:00",
                                     "zone": "Europe/Rome"})
    assert back["epoch_seconds"] == 0.0
    assert out("timestamp_convert", {"timestamp": 1000,
                                     "unit": "milliseconds"})[
        "epoch_seconds"] == 1.0

def test_validators():
    ip = out("validate_ip", {"ip": "192.168.1.1"})
    assert ip["valid"] is True and ip["version"] == 4 and ip["is_private"]
    ipv6 = out("validate_ip", {"ip": "2001:db8::1"})
    assert ipv6["valid"] is True and ipv6["version"] == 6
    assert out("validate_ip", {"ip": "999.1.1.1"})["valid"] is False
    url = out("validate_url", {"url": "https://user:secret@example.com:8443/p?q=1"})
    assert url["valid"] is True and url["host"] == "example.com"
    assert url["port"] == 8443 and url["has_credentials"] is True
    assert "secret" not in url["url"]
    assert out("validate_url", {"url": "ftp://example.com"})["valid"] is False
    assert out("validate_url", {"url": "https://exa mple.com"})["valid"] is False
    email = out("validate_email", {"email": "user+tag@Example.COM"})
    assert email["valid"] is True and email["plus_tag"] == "tag"
    assert email["normalized"] == "user+tag@example.com"
    for bad in ["no-at-sign", "a@@b.com", ".a@example.com", "a@example",
                "a@-example.com"]:
        assert out("validate_email", {"email": bad})["valid"] is False, bad
    parsed_uuid = out("validate_uuid",
                      {"uuid": "550e8400-e29b-41d4-a716-446655440000"})
    assert parsed_uuid["valid"] is True and parsed_uuid["version"] == 4
    assert out("validate_uuid", {"uuid": "not-a-uuid"})["valid"] is False
    assert out("validate_phone", {"phone": "+20 100 123 4567"})["valid"] is True
    assert out("validate_phone", {"phone": "0100 123 4567"})["valid"] is False
    mac = out("validate_mac", {"mac": "aa-bb-cc-dd-ee-ff"})
    assert mac["valid"] is True and mac["mac"] == "AA:BB:CC:DD:EE:FF"
    assert mac["is_locally_administered"] is True
    assert out("validate_mac", {"mac": "zz:bb:cc:dd:ee:ff"})["valid"] is False
    assert out("validate_iban",
               {"iban": "DE89 3704 0044 0532 0130 00"})["valid"] is True
    assert out("validate_iban",
               {"iban": "DE88 3704 0044 0532 0130 00"})["valid"] is False
    assert out("validate_isbn", {"isbn": "978-3-16-148410-0"})["valid"] is True
    assert out("validate_isbn", {"isbn": "978-3-16-148410-1"})["valid"] is False
    assert out("validate_isbn", {"isbn": "0-306-40615-2"})["valid"] is True
    domain = out("validate_domain", {"domain": "münchen.de"})
    assert domain["valid"] is True
    assert domain["ascii_domain"].startswith("xn--")
    assert out("validate_domain", {"domain": "-bad-.com"})["valid"] is False
    assert out("validate_domain", {"domain": "localhost"})["valid"] is False

def test_original_tools_hardened_and_extended():
    assert out("calc", {"expression": "17//5"})["result"] == 3
    assert out("calc", {"expression": "-(2+3)*4"})["result"] == -20
    stats = out("text_stats", {"text": "one two.\n\nthree!"})
    assert stats["words"] == 3 and stats["paragraphs"] == 2
    assert out("slugify", {"text": "مرحبا بالعالم", "allow_unicode": True})[
        "slug"] == "مرحبا-بالعالم"
    frequency = out("word_frequency", {"text": "a bb bb ccc ccc ccc",
                                       "top_n": 1, "min_length": 2})
    assert frequency["top"] == [{"word": "ccc", "count": 3}]
    links = out("extract_links", {
        "text": "see https://example.com/path. and https://example.com/path"})
    assert links["urls"] == ["https://example.com/path"]
    assert out("temperature_convert", {"value": 0, "from": "k"})["celsius"] \
        == -273.15
    assert out("csv_to_json", {"csv": "a;b\n1;2"})["rows"] == [
        {"a": "1", "b": "2"}]
    assert out("json_format", {"data": {"b": 2, "a": 1}, "indent": 0})[
        "formatted"].startswith("{")
    uuids = out("uuid_generate", {"count": 3})
    assert len(set(uuids["uuids"])) == 3
    strength = out("password_strength", {"password": "abc"})
    assert strength["label"] == "weak" and "digit" in strength["suggestions"]
    numbers = out("number_stats", {"numbers": [1, 2, 3, 4]})
    assert numbers["variance"] == pytest.approx(1.6667, abs=0.001)
    assert numbers["q1"] == 1.75 and numbers["modes"] == [1, 2, 3, 4]
    assert out("url_decode", {"text": "a%zz"})["valid_percent_encoding"] is False

@pytest.mark.parametrize("name,args", [
    ("calc", {"expression": "10**100000"}),
    ("calc", {"expression": "1/0"}),
    ("calc", {"expression": "True+1"}),
    ("text_stats", {"text": "x" * 20001}),
    ("arabic_normalize", {"text": 123}),
    ("reading_time", {"text": "hello", "words_per_minute": 10}),
    ("sort_lines", {"text": "\n".join(["x"] * 2001)}),
    ("json_flatten", {"json": "{invalid"}),
    ("csv_stats", {"csv": "a,a\n1,2"}),
    ("markdown_table", {"headers": ["a", "b"], "rows": [[1]]}),
    ("key_value_parse", {"text": "not a pair"}),
    ("percentage", {"mode": "what_percent", "part": 1, "total": 0}),
    ("compound_interest", {"principal": -1, "annual_rate_percent": 5,
                           "years": 1}),
    ("loan_payment", {"principal": 100, "annual_rate_percent": 5}),
    ("bmi", {"weight_kg": 70, "height": 10, "height_unit": "cm"}),
    ("is_prime", {"number": -3}),
    ("is_prime", {"number": True}),
    ("prime_factors", {"number": 1}),
    ("gcd_lcm", {"numbers": [5]}),
    ("fibonacci", {"n": 1001}),
    ("roman_convert", {"value": 4000}),
    ("roman_convert", {"roman": "IIII"}),
    ("base_convert", {"value": "2", "from_base": 2, "to_base": 10}),
    ("base_convert", {"value": "10", "to_base": 37}),
    ("fraction_simplify", {"numerator": 1, "denominator": 0}),
    ("weighted_average", {"values": [1], "weights": [1, 2]}),
    ("quadratic_roots", {"a": 0, "b": 1, "c": 1}),
    ("triangle_geometry", {"sides": [1, 2, 10]}),
    ("mass_convert", {"value": -1, "from": "kg", "to": "g"}),
    ("mass_convert", {"value": 1, "from": "kg", "to": "parsec"}),
    ("color_convert", {"hex": "#GGGGGG"}),
    ("color_convert", {"rgb": [256, 0, 0]}),
    ("weekday", {"date": "2026-02-30"}),
    ("business_days", {"start": "2026-12-20", "end": "2026-12-14"}),
    ("age_calculate", {"birth_date": "2999-01-01", "on_date": "2026-01-01"}),
    ("timezone_convert", {"datetime": "2026-01-01T00:00:00",
                          "to_zone": "Not/AZone"}),
    ("temperature_convert", {"value": -300, "from": "c"}),
    ("number_stats", {"numbers": [1, True]}),
    ("number_stats", {"numbers": [float("nan")]}),
    ("random_choice", {"values": [1], "count": 2, "replace": False}),
])
def test_tool_input_validation(name, args):
    with pytest.raises(ToolError):
        run_tool(name, args)

def test_run_tool_rejects_bad_argument_objects():
    with pytest.raises(ToolError):
        run_tool("calc", "not-a-dict")
    with pytest.raises(ToolError):
        run_tool("json_flatten", {"data": {"a": "x" * 100001}})
    nested = current = {}
    for _ in range(40):
        current["a"] = {}
        current = current["a"]
    with pytest.raises(ToolError):
        run_tool("json_flatten", {"data": nested})

def test_tool_search_categories_and_stats():
    from nova_api.services.tools import search_tools, tool_categories, tool_stats

    stats = tool_stats()
    assert stats["total"] == len(list_tools())
    assert stats["requires_approval"] >= 2
    assert any(c["category"] == "validate" for c in tool_categories())

    arabic = search_tools("arabic")
    assert arabic and all("arabic" in (
        t["name"] + t["description"] + t["category"]).casefold()
        for t in arabic)
    gated = search_tools(approval=True)
    assert gated and all(t["requires_approval"] for t in gated)
    assert search_tools(category="no-such-category") == []
    assert search_tools(risk="high") == gated or all(
        t["risk"] == "high" for t in search_tools(risk="high"))

def test_instruction_risk_scoring():
    from nova_api.services.policy import assess_instruction_risk

    assert assess_instruction_risk("summarize this article")["risk_level"] == "low"
    high = assess_instruction_risk("please delete the old report")
    assert high["risk_level"] == "high"
    assert high["requires_approval"] is True
    assert high["allowed"] is True
    critical = assess_instruction_risk("wipe database now")
    assert critical["risk_level"] == "critical"
    assert critical["allowed"] is False
    arabic = assess_instruction_risk("احذف الملف القديم")
    assert arabic["requires_approval"] is True

@pytest.mark.parametrize("number,words", [
    (0, "صفر"), (7, "سبعة"), (10, "عشرة"), (11, "أحد عشر"), (21, "واحد وعشرون"),
    (99, "تسعة وتسعون"), (100, "مئة"), (115, "مئة وخمسة عشر"), (200, "مئتان"),
    (1000, "ألف"), (2000, "ألفان"), (3000, "ثلاثة آلاف"), (11000, "أحد عشر ألف"),
    (12000, "اثنا عشر ألف"), (100000, "مئة ألف"), (2026, "ألفان وستة وعشرون"),
    (1000000, "مليون"), (2000000, "مليونان"), (5000000, "خمسة ملايين"),
    (-42, "سالب اثنان وأربعون"),
])
def test_arabic_number_words(number, words):
    result = out("arabic_number_words", {"number": number})
    assert result["words"] == words
    assert result["number"] == number

def test_arabic_number_words_digits_and_bounds():
    assert out("arabic_number_words", {"number": 2026})["arabic_digits"] == "٢٠٢٦"
    assert out("arabic_number_words", {"number": -5})["arabic_digits"] == "-٥"
    with pytest.raises(ToolError):
        out("arabic_number_words", {"number": 1_000_000_000})
    with pytest.raises(ToolError):
        out("arabic_number_words", {"number": 1.5})

def test_script_detect():
    arabic = out("script_detect", {"text": "مرحبا بالعالم"})
    assert arabic["dominant_script"] == "arabic"
    assert arabic["direction"] == "rtl" and arabic["arabic_percent"] == 100.0
    latin = out("script_detect", {"text": "hello nova 2026"})
    assert latin["dominant_script"] == "latin" and latin["direction"] == "ltr"
    assert latin["digits"] == 4
    mixed = out("script_detect", {"text": "الســلام hello"})
    assert mixed["tatweel"] == 2 and mixed["letters"] == 13
    assert mixed["arabic_percent"] == pytest.approx(61.5)
    vocalised = out("script_detect", {"text": "السَّلَامُ"})
    assert vocalised["diacritics"] == 4 and vocalised["arabic"] == 6
    digits_only = out("script_detect", {"text": "١٢٣"})
    assert digits_only["dominant_script"] == "none"
    assert digits_only["direction"] == "mixed"

def test_extract_dates_formats():
    result = out("extract_dates", {
        "text": "الاجتماع ١٦ ديسمبر ٢٠٢٦ أو 2026-12-20 و 25/12/2026"})
    assert [d["date"] for d in result["dates"]] == [
        "2026-12-16", "2026-12-20", "2026-12-25"]
    assert result["dates"][0]["original"] == "١٦ ديسمبر ٢٠٢٦"
    assert result["dates"][0]["weekday"] == "Wednesday"
    assert result["count"] == 3 and result["invalid_ignored"] == 0
    # Duplicates collapse and impossible dates are counted, not invented.
    deduped = out("extract_dates", {
        "text": "من 1 يناير 2026 إلى 2026-01-01 و 31/02/2026"})
    assert deduped["count"] == 1 and deduped["invalid_ignored"] == 1
    assert out("extract_dates", {"text": "لا تواريخ هنا"})["count"] == 0

def test_hijri_convert_both_directions():
    converted = out("hijri_convert", {"date": "2026-12-16"})
    assert converted["hijri"] == {"year": 1448, "month": 7, "day": 6,
                                   "month_name": "رجب",
                                   "formatted": "6 رجب 1448 هـ"}
    assert converted["calendar"] == "tabular"
    back = out("hijri_convert", {"year": 1448, "month": 7, "day": 6})
    assert (back["gregorian"], back["weekday"]) == ("2026-12-16", "Wednesday")
    ramadan = out("hijri_convert", {"year": 1445, "month": 9, "day": 1})
    assert ramadan["gregorian"] == "2024-03-11"
    assert ramadan["hijri"]["month_name"] == "رمضان"
    # Round-trip across a spread of dates.
    for iso in ["2000-01-01", "2024-02-29", "2030-06-15"]:
        hijri = out("hijri_convert", {"date": iso})["hijri"]
        again = out("hijri_convert", {"year": hijri["year"],
                                      "month": hijri["month"],
                                      "day": hijri["day"]})
        assert again["gregorian"] == iso
    with pytest.raises(ToolError):  # Safar has 29 days in the tabular year
        out("hijri_convert", {"year": 1448, "month": 2, "day": 30})
    with pytest.raises(ToolError):
        out("hijri_convert", {"year": 1448, "month": 13, "day": 1})

def test_linear_regression():
    perfect = out("linear_regression", {"x": [1, 2, 3], "y": [3, 5, 7],
                                        "predict_x": 4})
    assert (perfect["slope"], perfect["intercept"]) == (2.0, 1.0)
    assert perfect["r"] == 1.0 and perfect["r_squared"] == 1.0
    assert perfect["prediction"] == {"x": 4.0, "y": 9.0}
    noisy = out("linear_regression", {"x": [1, 2, 3, 4], "y": [2, 4, 5, 4]})
    assert noisy["slope"] == pytest.approx(0.7)
    assert noisy["intercept"] == pytest.approx(2.0)
    assert noisy["r_squared"] == pytest.approx(0.5158, abs=0.001)
    assert noisy["mae"] == pytest.approx(0.75)
    assert noisy["rmse"] == pytest.approx(0.7583, abs=0.001)
    assert noisy["max_abs_residual"] == pytest.approx(0.9)
    falling = out("linear_regression", {"x": [1, 2, 3], "y": [7, 5, 3]})
    assert falling["slope"] == -2.0 and falling["r"] == -1.0
    with pytest.raises(ToolError):
        out("linear_regression", {"x": [1, 2], "y": [1]})
    with pytest.raises(ToolError):
        out("linear_regression", {"x": [2, 2], "y": [1, 3]})

def test_text_and_json_diff():
    diff = out("text_diff", {"text": "a\nb\nc", "other": "a\nx\nc\nd"})
    assert diff["identical"] is False and diff["unchanged_lines"] == 2
    assert diff["added_lines"] == 2 and diff["removed_lines"] == 1
    assert "-b" in diff["diff"] and "+x" in diff["diff"]
    same = out("text_diff", {"text": "a\nb", "other": "a\nb"})
    assert same["identical"] is True and same["similarity"] == 1.0
    structural = out("json_diff", {"left": {"a": 1, "x": [1, 2], "gone": True},
                                   "right": {"a": 2, "x": [1, 9], "new": None}})
    by_path = {change["path"]: change for change in structural["changes"]}
    assert by_path["a"] == {"path": "a", "change": "changed", "old": 1, "new": 2}
    assert by_path["x[1]"]["new"] == 9
    assert by_path["gone"]["change"] == "removed"
    assert by_path["new"]["change"] == "added"
    assert (structural["added"], structural["removed"],
            structural["changed"]) == (1, 1, 2)
    assert out("json_diff", {"left": {"a": [1]}, "right": {"a": [1]}})[
        "identical"] is True
    # True and 1 are different JSON values even though True == 1 in Python.
    typed = out("json_diff", {"left": {"a": True}, "right": {"a": 1}})
    assert typed["changed"] == 1

@pytest.mark.parametrize("card,brand", [
    ("4242 4242 4242 4242", "visa"), ("5555-5555-5555-4444", "mastercard"),
    ("2223000048400011", "mastercard"), ("378282246310005", "amex"),
    ("6011111111111117", "discover"),
])
def test_validate_card_brands(card, brand):
    result = out("validate_card", {"card": card})
    assert result["valid"] is True and result["brand"] == brand
    assert result["masked"].endswith(card.replace(" ", "").replace("-", "")[-4:])
    # The full number must never come back out of the tool.
    assert card.replace(" ", "").replace("-", "") not in str(result)

def test_validate_card_rejects_bad_numbers():
    assert out("validate_card", {"card": "4242424242424241"})["valid"] is False
    short = out("validate_card", {"card": "1234"})
    assert short["valid"] is False and short["masked"] is None
    assert out("validate_card", {"card": "abcd efgh ijkl mnop"})["valid"] is False

def test_subnet_calc():
    lan = out("subnet_calc", {"cidr": "192.168.1.0/24",
                              "contains": "192.168.1.50"})
    assert lan["usable_hosts"] == 254 and lan["broadcast"] == "192.168.1.255"
    assert (lan["first_usable"], lan["last_usable"]) == ("192.168.1.1", "192.168.1.254")
    assert lan["is_private"] is True and lan["contains"]["inside"] is True
    outside = out("subnet_calc", {"cidr": "192.168.1.0/24",
                                  "contains": "10.0.0.1"})
    assert outside["contains"]["inside"] is False
    point_to_point = out("subnet_calc", {"cidr": "10.0.0.0/31"})
    assert point_to_point["usable_hosts"] == 2
    single = out("subnet_calc", {"cidr": "10.0.0.5/32"})
    assert single["usable_hosts"] == 1 and single["total_addresses"] == "1"
    v6 = out("subnet_calc", {"cidr": "2001:db8::/32",
                             "contains": "2001:db8::1"})
    assert v6["version"] == 6 and v6["contains"]["inside"] is True
    assert int(v6["total_addresses"]) == 2 ** 96
    with pytest.raises(ToolError):
        out("subnet_calc", {"cidr": "999.0.0.0/24"})
    with pytest.raises(ToolError):
        out("subnet_calc", {"cidr": "10.0.0.0/24", "contains": "not-an-ip"})

def test_tools_batch_endpoint_mixed_outcomes():
    headers = _headers()
    response = client.post("/v1/tools/batch", headers=headers, json={
        "items": [{"name": "calc", "args": {"expression": "6*7"}},
                  {"name": "arabic_number_words", "args": {"number": 2026}},
                  {"name": "calc", "args": {"expression": "1/0"}},
                  {"name": "http_get", "args": {"url": "https://example.com"}},
                  {"name": "no_such_tool", "args": {}}]})
    assert response.status_code == 200
    body = response.json()
    assert [item["ok"] for item in body["results"]] == [
        True, True, False, False, False]
    assert body["results"][0]["output"]["result"] == 42
    assert body["results"][3]["approval_required"] is True
    summary = body["summary"]
    assert (summary["succeeded"], summary["failed"],
            summary["approval_required"]) == (2, 3, 1)
    assert summary["stopped_early"] is False

def test_tools_batch_stop_on_error_and_limits():
    headers = _headers()
    stopped = client.post("/v1/tools/batch", headers=headers, json={
        "stop_on_error": True,
        "items": [{"name": "calc", "args": {"expression": "1/0"}},
                  {"name": "calc", "args": {"expression": "1+1"}}]})
    assert stopped.status_code == 200
    stopped_summary = stopped.json()["summary"]
    assert stopped_summary["executed"] == 1 and stopped_summary["stopped_early"]
    too_many = client.post("/v1/tools/batch", headers=headers, json={
        "items": [{"name": "echo", "args": {"text": "x"}}] * 21})
    assert too_many.status_code == 422
    empty = client.post("/v1/tools/batch", headers=headers, json={"items": []})
    assert empty.status_code == 422
    assert client.post("/v1/tools/batch", json={
        "items": [{"name": "echo", "args": {"text": "x"}}]}).status_code == 401

def test_tools_discovery_endpoints():
    headers = _headers()
    categories = client.get("/v1/tools/categories", headers=headers)
    assert categories.status_code == 200
    names = {entry["category"] for entry in categories.json()["categories"]}
    assert {"arabic", "validate", "math", "date"} <= names
    assert categories.json()["total_tools"] == len(list_tools())
    stats = client.get("/v1/tools/stats", headers=headers).json()["stats"]
    assert stats["total"] == len(list_tools()) and stats["requires_approval"] == 2
    searched = client.get("/v1/tools/search", headers=headers,
                          params={"q": "hijri"}).json()
    assert [tool["name"] for tool in searched["tools"]] == ["hijri_convert"]
    gated = client.get("/v1/tools/search", headers=headers,
                       params={"requires_approval": True}).json()
    assert {tool["name"] for tool in gated["tools"]} == {
        "http_get", "browser_fetch"}
    bad_risk = client.get("/v1/tools/search", headers=headers,
                          params={"risk": "extreme"})
    assert bad_risk.status_code == 400

def test_tools_recommend_english_and_arabic():
    headers = _headers()
    english = client.get("/v1/tools/recommend", headers=headers,
                         params={"q": "convert hijri date"}).json()
    assert english["recommendations"][0]["name"] == "hijri_convert"
    assert english["recommendations"][0]["score"] > 0
    assert english["recommendations"][0]["reasons"]
    arabic = client.get("/v1/tools/recommend", headers=headers,
                        params={"q": "تحويل تاريخ هجري"}).json()
    assert arabic["recommendations"][0]["name"] == "hijri_convert"
    card = client.get("/v1/tools/recommend", headers=headers,
                      params={"q": "تحقق بطاقة"}).json()
    assert card["recommendations"][0]["name"] == "validate_card"
    nothing = client.get("/v1/tools/recommend", headers=headers,
                         params={"q": "zzzzqqqq"}).json()
    assert nothing["count"] == 0

def test_tool_detail_related_and_example_run():
    headers = _headers()
    detail = client.get("/v1/tools/hijri_convert", headers=headers)
    assert detail.status_code == 200
    assert "weekday" in detail.json()["related_tools"]
    assert detail.json()["example_args"] == {"date": "2026-12-16"}
    example = client.post("/v1/tools/hijri_convert/example/run", headers=headers)
    assert example.status_code == 200
    assert example.json()["output"]["hijri"]["formatted"] == "6 رجب 1448 هـ"
    gated = client.post("/v1/tools/http_get/example/run", headers=headers)
    assert gated.status_code == 403
    assert gated.json()["detail"]["approval_required"] is True
    assert client.post("/v1/tools/nope/example/run",
                       headers=headers).status_code == 404

def test_tools_list_sorting_and_pagination():
    headers = _headers()
    page = client.get("/v1/tools", headers=headers,
                      params={"sort": "name", "limit": 5, "offset": 5}).json()
    assert page["count"] == 5 and page["has_more"] is True
    assert page["total_matching"] == len(list_tools())
    names = [tool["name"] for tool in page["tools"]]
    assert names == sorted(names)
    by_category = client.get("/v1/tools", headers=headers, params={
        "category": "arabic", "sort": "category"}).json()
    assert by_category["count"] >= 5
    assert all(tool["category"] == "arabic" for tool in by_category["tools"])
    by_risk = client.get("/v1/tools", headers=headers,
                         params={"sort": "risk", "limit": 500}).json()
    risks = [tool["risk"] for tool in by_risk["tools"]]
    assert risks[-2:] == ["high", "high"]
    assert client.get("/v1/tools", headers=headers,
                      params={"sort": "popularity"}).status_code == 400

def test_statistics_tools():
    stats = out("descriptive_stats", {"numbers": [1, 2, 2, 3, 4, 100]})
    assert stats["count"] == 6 and stats["median"] == 2.5
    assert stats["modes"] == [2.0] and stats["outliers"] == [100.0]
    assert stats["q1"] == 2.0 and stats["iqr"] == 1.75
    flat = out("descriptive_stats", {"numbers": [5, 5, 5]})
    assert flat["stdev"] == 0.0 and flat["outlier_count"] == 0
    corr = out("correlation", {"x": [1, 2, 3, 4], "y": [8, 6, 4, 2]})
    assert corr["pearson_r"] == -1.0 and corr["direction"] == "negative"
    assert corr["strength"] == "very_strong" and corr["r_squared"] == 1.0
    with pytest.raises(ToolError):
        out("correlation", {"x": [1, 1], "y": [2, 3]})
    with pytest.raises(ToolError):
        out("correlation", {"x": [1, 2], "y": [2]})
    moving = out("moving_average", {"numbers": [1, 2, 3, 4, 5],
                                    "window": 3})
    assert moving["values"] == [2.0, 3.0, 4.0] and moving["trend"] == "rising"
    weighted = out("moving_average", {"numbers": [10, 20], "window": 2,
                                      "mode": "weighted"})
    assert weighted["latest"] == 16.6666666667
    expo = out("moving_average", {"numbers": [10, 20], "mode": "exponential",
                                  "alpha": 0.5})
    assert expo["values"] == [10.0, 15.0]
    with pytest.raises(ToolError):
        out("moving_average", {"numbers": [1], "window": 5})
    hist = out("histogram", {"numbers": list(range(1, 11)), "bins": 5})
    assert [b["count"] for b in hist["bins"]] == [2, 2, 2, 2, 2]
    assert sum(b["percent"] for b in hist["bins"]) == 100.0
    same = out("histogram", {"numbers": [7, 7]})
    assert same["bins"][0]["count"] == 2 and same["bin_width"] == 0.0
    cagr = out("cagr_growth", {"start": 100, "end": 200, "years": 5,
                               "projection_years": 5})
    assert cagr["total_growth_percent"] == 100.0
    assert cagr["doubling_years"] == 5.0 and cagr["projected_value"] == 400.0
    with pytest.raises(ToolError):
        out("cagr_growth", {"start": 0, "end": 10, "years": 1})
