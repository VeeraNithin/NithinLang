# tests/test_redteam_audit.py
"""Red-Team Soundness & Edge-Case Audit tests for NithinLang v3.0.0."""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest
from click.testing import CliRunner

from nithinlang.cli import main
from nithinlang.healer import TruthHealer
from nithinlang.parser import NithinParser
from nithinlang.verifier import TruthVerifier
from nithinlang.wasm_emitter import WasmEmissionError, WasmEmitter


# ---------------------------------------------------------------------------
# 1. Vacuous / Contradictory Preconditions
# ---------------------------------------------------------------------------

def test_vacuous_contradictory_requires_is_rejected():
    src = """nithin
lang+ english
def vacuous(x):
    requires x > 10
    requires x < 5
    ensures result == 999
    return x
end nithin"""
    parsed = NithinParser().parse(src)
    assert parsed.success
    report = TruthVerifier().verify(parsed.translated_src)
    assert report.passed is False
    fn = report.functions[0]
    assert fn.status == "FAILED"
    assert "vacuous" in fn.message.lower() or "contradictory" in fn.message.lower()


def test_healer_never_emits_contradictory_requires():
    # `requires x < 0` + `ensures result >= 0` on `return x`:
    # Inserting `requires x >= 0` would be vacuous; healer must reject vacuousness
    # and fall back to a runtime guard (`code` strategy) rather than cheating!
    src = """nithin
lang+ english
def neg_to_pos(x):
    requires x < 0
    ensures result >= 0
    return x
end nithin"""
    res = TruthHealer().heal(src, max_iters=4, strategy="contract")
    assert res.healed is True
    rep = TruthVerifier().verify(NithinParser().parse(res.healed_source).translated_src)
    assert rep.passed is True
    assert not any("vacuous" in f.message.lower() for f in rep.functions)
    assert "if (x) < 0:" in res.healed_source


# ---------------------------------------------------------------------------
# 2. Z3 Solver Timeout
# ---------------------------------------------------------------------------

def test_z3_timeout_returns_unsupported_without_hanging():
    # Nonlinear 64-bit BitVec polynomial identity with 1ms timeout -> UNSUPPORTED cleanly
    src = """nithin
lang+ english
def poly64(a, b, c):
    requires a >= -1000 and a <= 1000
    requires b >= -1000 and b <= 1000
    requires c >= -1000 and c <= 1000
    ensures (a + b) * (b + c) * (a + c) == (a + b) * (b + c) * (a + c) + 0 * result
    return a * b + b * c + a * c
end nithin"""
    parsed = NithinParser().parse(src)
    assert parsed.success
    rep = TruthVerifier(timeout_ms=1).verify(parsed.translated_src, bitvec=64)
    assert rep.elapsed_ms < 2000.0
    assert rep.functions[0].status in ("UNSUPPORTED", "PROVED")


# ---------------------------------------------------------------------------
# 3. Nested While Loop Havoc Soundness
# ---------------------------------------------------------------------------

def test_nested_if_mutation_inside_while_is_havoced():
    # `x` starts at 0, mutated inside nested `if` inside `while`,
    # invariant omits `x == 0`, so `ensures result == 0` MUST FAIL!
    src = """nithin
lang+ english
def leaky_loop(n):
    requires n > 0
    ensures result == 0
    x = 0
    i = 0
    while i < n:
        invariant i >= 0 and i <= n
        decreases n - i
        if i == 2:
            x = 99
        i = i + 1
    return x
end nithin"""
    parsed = NithinParser().parse(src)
    assert parsed.success
    rep = TruthVerifier().verify(parsed.translated_src)
    assert rep.passed is False
    assert rep.functions[0].status == "FAILED"


def test_nested_while_inside_while_havocs_inner_mutations():
    src = """nithin
lang+ english
def nested_while_bug(n):
    requires n > 0
    ensures result == 0
    x = 0
    i = 0
    while i < n:
        invariant i >= 0 and i <= n
        decreases n - i
        j = 0
        while j < 2:
            invariant j >= 0 and j <= 2
            decreases 2 - j
            x = x + 1
            j = j + 1
        i = i + 1
    return x
end nithin"""
    parsed = NithinParser().parse(src)
    assert parsed.success
    rep = TruthVerifier().verify(parsed.translated_src)
    assert rep.passed is False
    assert rep.functions[0].status == "FAILED"


# ---------------------------------------------------------------------------
# 4. Negative Integer Division Semantics (Verifier vs WASM)
# ---------------------------------------------------------------------------

def test_negative_division_semantics_bitvec_matches_wasm(tmp_path):
    # In Python Int mode: -7 // 2 == -4.
    # In BitVec-32 & WASM i32.div_s / i32.rem_s (truncating toward 0): -7 / 2 == -3, -7 % 2 == -1.
    int_src = """nithin
lang+ english
def py_floor_div():
    ensures result == -4
    return -7 // 2
end nithin"""
    p_int = NithinParser().parse(int_src)
    assert TruthVerifier().verify(p_int.translated_src, bitvec=None).passed is True

    bv_src = """nithin
lang+ english
def trunc_div(a, b):
    requires a >= -1000 and a <= 1000
    requires b >= -1000 and b <= 1000 and b != 0
    return a // b

def trunc_mod(a, b):
    requires a >= -1000 and a <= 1000
    requires b >= -1000 and b <= 1000 and b != 0
    return a % b

def check_neg_trunc():
    ensures result == -3
    return -7 // 2
end nithin"""
    p_bv = NithinParser().parse(bv_src)
    rep_bv = TruthVerifier().verify(p_bv.translated_src, bitvec=32)
    assert rep_bv.passed is True, rep_bv.functions

    art = WasmEmitter().emit(p_bv.translated_src, report=rep_bv, bitvec=32)
    wasm_path = tmp_path / "neg_div.wasm"
    wasm_path.write_bytes(art.wasm_bytes)

    node_bin = shutil.which("node")
    if node_bin:
        js = (
            "const fs=require('fs');"
            "WebAssembly.instantiate(fs.readFileSync(process.argv[1])).then(({instance})=>{"
            "const e=instance.exports;"
            "console.log(JSON.stringify([e.trunc_div(-7,2), e.trunc_mod(-7,2), e.trunc_div(7,-2), e.check_neg_trunc()]));"
            "});"
        )
        proc = subprocess.run([node_bin, "-e", js, str(wasm_path)], capture_output=True, text=True, check=True)
        assert json.loads(proc.stdout.strip()) == [-3, -1, -3, -3]


# ---------------------------------------------------------------------------
# 5. WASM Nested Control Flow & Negative SLEB128 Constants
# ---------------------------------------------------------------------------

def test_wasm_nested_control_flow_and_negative_constants(tmp_path):
    src = """nithin
lang+ english
def loop_with_if_else(n):
    requires n >= 0 and n <= 100
    ensures result >= -100000
    i = 0
    acc = 0
    while i < n:
        invariant i >= 0 and i <= n and acc >= -1000 * i and acc <= 1000 * i
        decreases n - i
        if i % 2 == 0:
            acc = acc + 10
        else:
            acc = acc - 3
        i = i + 1
    return acc

def early_return_in_loop(n, target):
    requires n >= 0 and n <= 100
    i = 0
    while i < n:
        invariant i >= 0 and i <= n
        decreases n - i
        if i == target:
            return i * 100
        i = i + 1
    return -100000

def neg_consts(x):
    requires x >= -100000 and x <= 100000
    return x + -65 - 128 + -1
end nithin"""
    parsed = NithinParser().parse(src)
    assert parsed.success
    rep = TruthVerifier().verify(parsed.translated_src, bitvec=32)
    assert rep.passed is True, rep.functions

    art = WasmEmitter().emit(parsed.translated_src, report=rep, bitvec=32)
    wasm_path = tmp_path / "nested.wasm"
    wasm_path.write_bytes(art.wasm_bytes)

    node_bin = shutil.which("node")
    if node_bin:
        js = (
            "const fs=require('fs');"
            "WebAssembly.instantiate(fs.readFileSync(process.argv[1])).then(({instance})=>{"
            "const e=instance.exports;"
            "console.log(JSON.stringify(["
            "e.loop_with_if_else(4), "
            "e.early_return_in_loop(10, 3), "
            "e.early_return_in_loop(5, 99), "
            "e.neg_consts(200)"
            "]));"
            "});"
        )
        proc = subprocess.run([node_bin, "-e", js, str(wasm_path)], capture_output=True, text=True, check=True)
        # loop_with_if_else(4): i=0(+10), i=1(-3), i=2(+10), i=3(-3) => 14
        # early_return_in_loop(10, 3) => 300; (5, 99) => -100000
        # neg_consts(200): 200 - 65 - 128 - 1 = 6
        assert json.loads(proc.stdout.strip()) == [14, 300, -100000, 6]


# ---------------------------------------------------------------------------
# 6. BitVec Default for WasmEmitter & emit-wasm CLI
# ---------------------------------------------------------------------------

def test_emit_wasm_defaults_to_bitvec_32_and_supports_i64_and_unbounded(tmp_path):
    src = """nithin
lang+ english
def raw_add(a, b):
    return a + b
end nithin"""
    nl_file = tmp_path / "raw_add.nl"
    nl_file.write_text(src, encoding="utf-8")

    parsed = NithinParser().parse(src)
    # WasmEmitter().emit defaults to bitvec=32 and MUST block raw a + b overflow
    with pytest.raises(WasmEmissionError):
        WasmEmitter().emit(parsed.translated_src)

    runner = CliRunner()
    out_wasm = tmp_path / "raw.wasm"

    # CLI default blocks overflow
    res_def = runner.invoke(main, ["emit-wasm", str(nl_file), "-o", str(out_wasm)])
    assert res_def.exit_code == 1
    assert not out_wasm.exists()

    # --unbounded-int allows unbounded proof
    res_unb = runner.invoke(main, ["emit-wasm", str(nl_file), "--unbounded-int", "-o", str(out_wasm)])
    assert res_unb.exit_code == 0, res_unb.output
    assert out_wasm.is_file()

    # --i64 with bounded 64-bit file emits i64 WASM and runs with BigInt in Node.js
    src64 = """nithin
lang+ english
def add64(a, b):
    requires a >= -1000000000000 and a <= 1000000000000
    requires b >= -1000000000000 and b <= 1000000000000
    return a + b
end nithin"""
    nl64 = tmp_path / "add64.nl"
    nl64.write_text(src64, encoding="utf-8")
    out64 = tmp_path / "add64.wasm"
    res_64 = runner.invoke(main, ["emit-wasm", str(nl64), "--i64", "-o", str(out64)])
    assert res_64.exit_code == 0, res_64.output
    assert "i64" in res_64.output

    node_bin = shutil.which("node")
    if node_bin:
        js = (
            "const fs=require('fs');"
            "WebAssembly.instantiate(fs.readFileSync(process.argv[1])).then(({instance})=>{"
            "console.log(instance.exports.add64(5000000000n, 7000000000n).toString());"
            "});"
        )
        proc = subprocess.run([node_bin, "-e", js, str(out64)], capture_output=True, text=True, check=True)
        assert proc.stdout.strip() == "12000000000"
