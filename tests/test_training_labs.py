"""Training-lab fixtures: passive local scans, honest misses."""
from nova_api.services import training_labs


def test_all_labs_scan_locally_with_honest_counts():
    report = training_labs.scan_all_training_labs()
    assert report["total_count"] == 35
    assert report["found_count"] + report["missed_count"] == 35
    assert 0 < report["found_count"] < 35
    assert "مش التطبيقات الأصلية" in report["scope_ar"]
    for lab in report["labs"]:
        assert lab["host"].endswith(".invalid")
        assert lab["duration_ms"] >= 0
        for missed in lab["missed"]:
            assert missed["why_missed_ar"]


def test_each_lab_finds_passive_issues_and_misses_logic():
    juice = training_labs.scan_training_lab("juice-shop-inspired")
    assert juice["found_count"] == 9
    assert {m["id"] for m in juice["missed"]} == {
        "reflected-xss-search", "idor-basket",
        "coupon-logic-bypass", "jwt-alg-confusion"}
    dvwa = training_labs.scan_training_lab("dvwa-inspired")
    assert dvwa["found_count"] == 10
    assert {m["id"] for m in dvwa["missed"]} == {
        "unrestricted-upload", "command-injection-ping", "sqli-login"}
    goat = training_labs.scan_training_lab("webgoat-inspired")
    assert goat["found_count"] == 5
    assert goat["missed_count"] == 4
