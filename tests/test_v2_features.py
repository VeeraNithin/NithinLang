# tests/test_v2_features.py
"""Tests for NithinLang v2.0.0: modular verification, certificates, CEmitter, and CLI."""

from __future__ import annotations

import json
import os
import shutil
import subprocess

import pytest
from click.testing import CliRunner

from nithinlang import __version__
from nithinlang.c_emitter import CEmissionError, CEmitter
from nithinlang.cli import main
from nithinlang.parser import NithinParser
from nithinlang.verifier import TruthVerifier, export_certificate, verify_certificate


REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
EXAMPLES_DIR = os.path.join(REPO_ROOT, "src", "nithinlang", "examples")


def test_version_is_at_least_2_0_0():
    major = int(__version__.split(".")[0])
    assert major >= 2


def test_skill_file_exists():
    skill_path = os.path.join(REPO_ROOT, "skills", "nithinlang", "SKILL.md")
    assert os.path.isfile(skill_path)
    with open(skill_path, "r", encoding="utf-8") as fh:
        content = fh.read()
    assert "name: nithinlang" in content
    assert "avasaram" in content
    assert "nithin emit-c" in content


def test_modular_interprocedural_verification_passes():
    src = """nithin
lang+ english
def clamp_0_100(x):
    ensures result >= 0 and result <= 100
    if x < 0:
        return 0
    if x > 100:
        return 100
    return x

def scaled_percent(val, total):
    requires val >= 0 and total > 0
    ensures result >= 0 and result <= 100
    pct = (val * 100) // total
    return clamp_0_100(pct)
end nithin"""
    parsed = NithinParser().parse(src)
    assert parsed.success
    report = TruthVerifier().verify(parsed.translated_src)
    assert report.passed is True
    assert all(fn.status == "PROVED" for fn in report.functions)


def test_modular_interprocedural_catches_violated_callee_requires():
    src = """nithin
lang+ english
def safe_inv(d):
    requires d != 0
    ensures result * d == 1
    return 1 / d

def bad_caller(x):
    return safe_inv(x)
end nithin"""
    parsed = NithinParser().parse(src)
    assert parsed.success
    report = TruthVerifier().verify(parsed.translated_src)
    assert report.passed is False
    by_name = {fn.name: fn for fn in report.functions}
    assert by_name["safe_inv"].status == "PROVED"
    assert by_name["bad_caller"].status == "FAILED"
    assert by_name["bad_caller"].counterexample is not None
    assert by_name["bad_caller"].counterexample["x"] == 0
    assert "safe_inv" in by_name["bad_caller"].message


def test_direct_recursion_is_unsupported_not_infinite():
    src = """nithin
lang+ english
def fact(n):
    requires n >= 0
    if n <= 1:
        return 1
    return n * fact(n - 1)
end nithin"""
    parsed = NithinParser().parse(src)
    assert parsed.success
    report = TruthVerifier().verify(parsed.translated_src)
    assert report.functions[0].status == "UNSUPPORTED"
    assert "recursion" in report.functions[0].message.lower()


def test_proof_certificate_export_and_tamper_detection(tmp_path):
    nl_file = tmp_path / "safe.nl"
    raw = """nithin
lang+ english
def safe_add(a, b):
    requires a >= 0 and b >= 0
    ensures result >= 0
    return a + b
end nithin"""
    nl_file.write_text(raw, encoding="utf-8")

    parsed = NithinParser().parse_file(str(nl_file))
    report = TruthVerifier().verify(parsed.translated_src)
    assert report.passed is True

    cert_path = export_certificate(str(nl_file), parsed.raw_source, report)
    assert os.path.isfile(cert_path)

    data = json.loads(open(cert_path, "r", encoding="utf-8").read())
    assert data["passed"] is True
    assert data["nithinlang_version"] == __version__
    assert data["source_file"] == "safe.nl"

    ok, msg = verify_certificate(str(nl_file), cert_path)
    assert ok is True, msg

    # Tamper 1 byte in source file
    nl_file.write_text(raw.replace("a + b", "a - b"), encoding="utf-8")
    ok_after, msg_after = verify_certificate(str(nl_file), cert_path)
    assert ok_after is False
    assert "mismatch" in msg_after.lower()


def test_certificate_refused_for_failed_verification(tmp_path):
    nl_file = tmp_path / "bad.nl"
    raw = """nithin
lang+ english
def bad_div(a, b):
    return a / b
end nithin"""
    nl_file.write_text(raw, encoding="utf-8")
    parsed = NithinParser().parse_file(str(nl_file))
    report = TruthVerifier().verify(parsed.translated_src)
    assert report.passed is False
    with pytest.raises(ValueError):
        export_certificate(str(nl_file), raw, report)


def test_c_emitter_blocks_unverified_and_emits_c99_and_esp32(tmp_path):
    buggy = """nithin
lang+ english
def bad(a, b):
    return a / b
end nithin"""
    bad_parsed = NithinParser().parse(buggy)
    with pytest.raises(CEmissionError):
        CEmitter().emit(bad_parsed.translated_src, raw_source=buggy)

    motor_path = os.path.join(EXAMPLES_DIR, "verified_esp32_motor.nl")
    parsed = NithinParser().parse_file(motor_path)
    report = TruthVerifier().verify(parsed.translated_src)
    assert report.passed is True

    c99_code = CEmitter().emit(
        parsed.translated_src,
        raw_source=parsed.raw_source,
        report=report,
        esp32=False,
        source_name="verified_esp32_motor.nl",
    )
    assert "#include <stdint.h>" in c99_code
    assert "#include <stdbool.h>" in c99_code
    assert "int64_t clamp_pwm(int64_t raw_pwm)" in c99_code
    assert "__nl_" not in c99_code

    esp32_code = CEmitter().emit(
        parsed.translated_src,
        raw_source=parsed.raw_source,
        report=report,
        esp32=True,
        source_name="verified_esp32_motor.nl",
    )
    assert "#include <Arduino.h>" in esp32_code
    assert 'extern "C"' in esp32_code
    assert "int32_t clamp_pwm(int32_t raw_pwm)" in esp32_code
    assert "malloc" not in esp32_code

    compiler_bin = shutil.which("gcc") or shutil.which("clang")
    if compiler_bin:
        c_file = tmp_path / "motor.c"
        c_file.write_text(c99_code, encoding="utf-8")
        proc = subprocess.run(
            [compiler_bin, "-std=c99", "-fsyntax-only", str(c_file)],
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, proc.stderr


def test_cli_verify_cert_and_emit_c(tmp_path):
    runner = CliRunner()
    src_motor = os.path.join(EXAMPLES_DIR, "verified_esp32_motor.nl")
    work_nl = tmp_path / "motor.nl"
    work_nl.write_text(open(src_motor, "r", encoding="utf-8").read(), encoding="utf-8")

    res_cert = runner.invoke(main, ["verify", str(work_nl), "--cert"])
    assert res_cert.exit_code == 0, res_cert.output
    cert_file = tmp_path / "motor.nl.proof.json"
    assert cert_file.is_file()

    res_chk = runner.invoke(main, ["verify", str(work_nl), "--check-cert", str(cert_file)])
    assert res_chk.exit_code == 0, res_chk.output

    out_h = tmp_path / "motor_esp32.h"
    res_emit = runner.invoke(main, ["emit-c", str(work_nl), "--esp32", "-o", str(out_h)])
    assert res_emit.exit_code == 0, res_emit.output
    assert out_h.is_file()

    bug_path = os.path.join(EXAMPLES_DIR, "verified_bug_demo.nl")
    out_bad = tmp_path / "bad.c"
    res_bad = runner.invoke(main, ["emit-c", bug_path, "-o", str(out_bad)])
    assert res_bad.exit_code == 1
    assert not out_bad.exists()
