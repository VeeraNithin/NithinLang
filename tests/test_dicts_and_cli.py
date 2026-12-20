# tests/test_dicts_and_cli.py
"""Tests for dictionary fixes, parser contracts, compiler execution, and CLI exit codes."""

from __future__ import annotations

import os
from click.testing import CliRunner

from nithinlang.cli import main
from nithinlang.compiler import NithinCompiler
from nithinlang.dicts import load_language
from nithinlang.parser import NithinParser


EXAMPLES_DIR = os.path.join(
    os.path.dirname(__file__), "..", "src", "nithinlang", "examples"
)


def test_load_language_strips_metadata_keys():
    telugu = load_language("telugu")
    hindi = load_language("hindi")

    assert "_comment" not in telugu
    assert "_comment" not in hindi
    assert all(not k.startswith("_") for k in telugu)
    assert all(not k.startswith("_") for k in hindi)

    assert telugu["nijam"] == "True"
    assert telugu["abaddham"] == "False"
    assert telugu["shunyam"] == "None"
    assert telugu["avasaram"] == "requires"
    assert telugu["haami"] == "ensures"
    assert telugu["sthiram"] == "invariant"

    assert hindi["sach"] == "True"
    assert hindi["jhooth"] == "False"
    assert hindi["khali"] == "None"
    assert hindi["shart"] == "requires"
    assert hindi["vaada"] == "ensures"
    assert hindi["niyam"] == "invariant"


def test_telugu_booleans_and_none_execute(capsys):
    src = """nithin
lang+ telugu
a = nijam
b = abaddham
c = shunyam
raayi(a, b, c)
end nithin"""
    res = NithinParser().parse(src)
    assert res.success
    comp = NithinCompiler().compile_and_run(res)
    assert comp.success, comp.errors
    out = capsys.readouterr().out.strip()
    assert out == "True False None"


def test_hindi_booleans_and_none_execute(capsys):
    src = """nithin
lang+ hindi
a = sach
b = jhooth
c = khali
likho(a, b, c)
end nithin"""
    res = NithinParser().parse(src)
    assert res.success
    comp = NithinCompiler().compile_and_run(res)
    assert comp.success, comp.errors
    out = capsys.readouterr().out.strip()
    assert out == "True False None"


def test_parser_preserves_lines_and_transforms_contracts():
    src = """nithin
lang+ telugu
cheyyandi safe_div(a, b):
    avasaram b != 0  # divisor check
    haami result * b == a
    sthiram b != 0
    tiskonu a / b
end nithin"""
    res = NithinParser().parse(src)
    assert res.success
    lines = res.translated_src.splitlines()
    assert len(lines) == 5
    assert "__nl_requires__('b != 0')" in lines[1]
    assert "# divisor check" in lines[1]
    assert "__nl_ensures__('result * b == a')" in lines[2]
    assert "__nl_invariant__('b != 0')" in lines[3]
    assert len(res.contracts) == 3


def test_llvm_jit_strips_contract_markers_and_runs():
    src = """nithin
lang+ english
def add_pos(a: int, b: int) -> int:
    requires a >= 0
    requires b >= 0
    ensures result >= 0
    return a + b
res = add_pos(12, 30)
print(res)
end nithin"""
    res = NithinParser().parse(src)
    assert res.success
    comp = NithinCompiler().compile_and_run(res, verify=True)
    assert comp.success, comp.errors


def test_runtime_checks_raises_on_bad_call():
    src = """nithin
lang+ english
def pos(x):
    requires x > 0
    return x
pos(-5)
end nithin"""
    res = NithinParser().parse(src)
    assert res.success
    comp = NithinCompiler(runtime_checks=True).compile_and_run(res)
    assert not comp.success
    assert any("Contract failed" in err for err in comp.errors)


def test_cli_verify_and_run_verified_telugu():
    runner = CliRunner()
    path = os.path.join(EXAMPLES_DIR, "verified_telugu.nl")

    verify_res = runner.invoke(main, ["verify", path])
    assert verify_res.exit_code == 0, verify_res.output
    assert "PROVED" in verify_res.output

    run_res = runner.invoke(main, ["run", path, "--verify"])
    assert run_res.exit_code == 0, run_res.output
    assert "safe_div(20, 4) = 5.0" in run_res.output
    assert "non_negative_abs(-42) = 42" in run_res.output
    assert "withdraw(1000, 350) = 650" in run_res.output


def test_cli_verify_and_run_bug_demo_blocks_execution():
    runner = CliRunner()
    path = os.path.join(EXAMPLES_DIR, "verified_bug_demo.nl")

    verify_res = runner.invoke(main, ["verify", path])
    assert verify_res.exit_code == 1, verify_res.output
    assert "FAILED" in verify_res.output

    run_res = runner.invoke(main, ["run", path, "--verify"])
    assert run_res.exit_code == 1, run_res.output
    # Ensure blocked before executing print() statements
    assert "unsafe_div(10, 2) =" not in run_res.output


def test_existing_examples_still_run(tmp_path):
    runner = CliRunner()
    # Run inside tmp_path so test_out.txt doesn't pollute repo
    cwd = os.getcwd()
    try:
        os.chdir(tmp_path)
        for fname in ("hello_telugu.nl", "hello_hindi.nl", "ai_demo.nl"):
            path = os.path.abspath(os.path.join(EXAMPLES_DIR, fname))
            res = runner.invoke(main, ["run", path])
            assert res.exit_code == 0, f"{fname} failed: {res.output}"
    finally:
        os.chdir(cwd)
