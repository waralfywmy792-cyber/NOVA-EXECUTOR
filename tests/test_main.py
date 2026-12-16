import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from main import run


def test_echo():
    assert run("echo سلام") == "سلام"


def test_calc():
    assert run("calc 2+3*4") == "14"


def test_unknown():
    assert "غير معروف" in run("rm -rf /")
