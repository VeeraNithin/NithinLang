# tests/test_truth_layer.py
"""Unit tests for TruthVerifier (Truth Layer v1)."""

from __future__ import annotations

from nithinlang.parser import NithinParser
from nithinlang.verifier import TruthVerifier


def _verify_nl(source: str):
    parsed = NithinParser().parse(source)
    assert parsed.success, parsed.errors
    return TruthVerifier().verify(parsed.translated_src)


def test_proved_safe_div_english():
    report = _verify_nl("""nithin
lang+ english
def safe_div(a, b):
    requires b != 0
    ensures result * b == a
    return a / b
end nithin""")
    assert report.passed is True
    assert len(report.functions) == 1
    fn = report.functions[0]
    assert fn.status == "PROVED"
    assert fn.obligations_checked >= 2
    assert fn.counterexample is None


def test_proved_hindi_contracts():
    report = _verify_nl("""nithin
lang+ hindi
kaam clamped_add(a, b):
    shart a >= 0 aur b >= 0
    vaada result >= 0
    wapas a + b
end nithin""")
    assert report.passed is True
    assert report.functions[0].status == "PROVED"


def test_proved_branch_guarded_division():
    report = _verify_nl("""nithin
lang+ english
def guarded_div(a, b):
    ensures result >= 0 or result < 0
    if b == 0:
        return 0
    return a / b
end nithin""")
    assert report.passed is True
    assert report.functions[0].status == "PROVED"


def test_catches_divide_by_zero_counterexample():
    report = _verify_nl("""nithin
lang+ english
def bad_div(a, b):
    return a / b
end nithin""")
    assert report.passed is False
    fn = report.functions[0]
    assert fn.status == "FAILED"
    assert fn.counterexample is not None
    assert fn.counterexample["b"] == 0
    assert "Division by zero" in fn.message


def test_catches_modulo_by_zero_counterexample():
    report = _verify_nl("""nithin
lang+ english
def bad_mod(a, b):
    return a % b
end nithin""")
    assert report.passed is False
    fn = report.functions[0]
    assert fn.status == "FAILED"
    assert fn.counterexample is not None
    assert fn.counterexample["b"] == 0
    assert "Modulo by zero" in fn.message


def test_catches_violated_ensures_with_counterexample():
    report = _verify_nl("""nithin
lang+ telugu
cheyyandi bad_sub(a, b):
    avasaram a >= 0 mariyu_kuda b >= 0
    haami result >= 0
    tiskonu a - b
end nithin""")
    assert report.passed is False
    fn = report.functions[0]
    assert fn.status == "FAILED"
    assert fn.counterexample is not None
    assert fn.counterexample["a"] < fn.counterexample["b"]
    assert "Postcondition" in fn.message


def test_constant_list_bounds_proved_and_failed():
    ok_report = _verify_nl("""nithin
lang+ english
def pick(i):
    items = [10, 20, 30]
    requires i >= 0 and i < 3
    ensures result >= 10
    return items[i]
end nithin""")
    assert ok_report.passed is True
    assert ok_report.functions[0].status == "PROVED"

    bad_report = _verify_nl("""nithin
lang+ english
def bad_pick(i):
    items = [10, 20, 30]
    requires i >= 0
    return items[i]
end nithin""")
    assert bad_report.passed is False
    fn = bad_report.functions[0]
    assert fn.status == "FAILED"
    assert fn.counterexample is not None
    assert fn.counterexample["i"] >= 3


def test_symbolic_len_bounds_proved_and_failed():
    ok_report = _verify_nl("""nithin
lang+ english
def head(arr):
    requires len(arr) > 0
    return arr[0]
end nithin""")
    assert ok_report.passed is True
    assert ok_report.functions[0].status == "PROVED"

    bad_report = _verify_nl("""nithin
lang+ english
def bad_head(arr):
    requires len(arr) >= 0
    return arr[0]
end nithin""")
    assert bad_report.passed is False
    assert bad_report.functions[0].status == "FAILED"


def test_verification_speed_under_100ms():
    report = _verify_nl("""nithin
lang+ english
def f1(x, y):
    requires x > 0 and y > 0
    ensures result > 0
    return x + y

def f2(a, b):
    requires b != 0
    ensures result * b == a
    return a / b
end nithin""")
    assert report.passed is True
    assert report.elapsed_ms < 100.0
