# tests/test_v3_features.py
"""Tests for NithinLang v3.0.0: loop invariants, decreases, BitVec, WASM, TruthHealer, Playground."""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import threading
import urllib.request

import pytest
from click.testing import CliRunner

from nithinlang import __version__
from nithinlang.cli import main
from nithinlang.healer import TruthHealer
from nithinlang.parser import NithinParser
from nithinlang.playground import create_playground_server
from nithinlang.verifier import TruthVerifier
from nithinlang.wasm_emitter import WasmEmissionError, WasmEmitter


REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
EXAMPLES_DIR = os.path.join(REPO_ROOT, "src", "nithinlang", "examples")


def test_version_is_3_0_1():
    assert __version__ == "3.0.1"


def test_cli_version_subcommand_and_flag():
    runner = CliRunner()
    res_sub = runner.invoke(main, ["version"])
    assert res_sub.exit_code == 0, res_sub.output
    assert f"NithinLang v{__version__}" in res_sub.output

    res_flag = runner.invoke(main, ["--version"])
    assert res_flag.exit_code == 0, res_flag.output
    assert f"NithinLang v{__version__}" in res_flag.output


def test_while_loop_invariant_proved_and_failed():
    ok_src = """nithin
lang+ english
def count_up(n):
    requires n >= 0
    ensures result == n
    i = 0
    while i < n:
        invariant i >= 0 and i <= n
        decreases n - i
        i = i + 1
    return i
end nithin"""
    p_ok = NithinParser().parse(ok_src)
    assert p_ok.success
    rep_ok = TruthVerifier().verify(p_ok.translated_src)
    assert rep_ok.passed is True
    assert rep_ok.functions[0].status == "PROVED"

    bad_inv_src = """nithin
lang+ english
def broken_inv(n):
    requires n > 0
    i = 0
    while i < n:
        invariant i >= 0 and i < n
        i = i + 1
    return i
end nithin"""
    p_bad = NithinParser().parse(bad_inv_src)
    assert p_bad.success
    rep_bad = TruthVerifier().verify(p_bad.translated_src)
    assert rep_bad.passed is False
    assert rep_bad.functions[0].status == "FAILED"
    assert "inductive step" in rep_bad.functions[0].message.lower()


def test_while_loop_termination_decreases_proved_and_failed():
    loop_path = os.path.join(EXAMPLES_DIR, "verified_loop_proof.nl")
    p_ok = NithinParser().parse_file(loop_path)
    assert p_ok.success
    rep_ok = TruthVerifier().verify(p_ok.translated_src)
    assert rep_ok.passed is True, rep_ok.functions
    assert all(fn.status == "PROVED" for fn in rep_ok.functions)

    inf_src = """nithin
lang+ english
def infinite_loop(n):
    requires n >= 0
    i = 0
    while i < n:
        invariant i >= 0 and i <= n
        decreases n - i
        i = i + 0
    return i
end nithin"""
    p_inf = NithinParser().parse(inf_src)
    assert p_inf.success
    rep_inf = TruthVerifier().verify(p_inf.translated_src)
    assert rep_inf.passed is False
    assert rep_inf.functions[0].status == "FAILED"
    assert "strictly decrease" in rep_inf.functions[0].message.lower()


def test_bitvec_32_catches_overflow_and_proves_bounded():
    unbounded_src = """nithin
lang+ english
def add_ints(a, b):
    return a + b
end nithin"""
    p_unb = NithinParser().parse(unbounded_src)
    assert p_unb.success

    # Unbounded Int passes
    assert TruthVerifier().verify(p_unb.translated_src, bitvec=None).passed is True

    # 32-bit BitVec catches overflow
    rep_bv = TruthVerifier().verify(p_unb.translated_src, bitvec=32)
    assert rep_bv.passed is False
    fn = rep_bv.functions[0]
    assert fn.status == "FAILED"
    assert "32-bit" in fn.message
    assert fn.counterexample is not None
    assert (fn.counterexample["a"] + fn.counterexample["b"]) > 2147483647 or (fn.counterexample["a"] + fn.counterexample["b"]) < -2147483648

    bounded_src = """nithin
lang+ english
def safe_add32(a, b):
    requires a >= -1000000 and a <= 1000000
    requires b >= -1000000 and b <= 1000000
    ensures result == a + b
    return a + b
end nithin"""
    p_bnd = NithinParser().parse(bounded_src)
    assert p_bnd.success
    rep_bnd = TruthVerifier().verify(p_bnd.translated_src, bitvec=32)
    assert rep_bnd.passed is True
    assert rep_bnd.functions[0].status == "PROVED"


def test_wasm_emitter_generates_valid_wasm_and_executes(tmp_path):
    # Blocks unverified code
    bug_path = os.path.join(EXAMPLES_DIR, "verified_bug_demo.nl")
    bug_parsed = NithinParser().parse_file(bug_path)
    with pytest.raises(WasmEmissionError):
        WasmEmitter().emit(bug_parsed.translated_src)

    # Emits verified_telugu.nl and verified_loop_proof.nl
    for fname in ("verified_telugu.nl", "verified_loop_proof.nl"):
        path = os.path.join(EXAMPLES_DIR, fname)
        parsed = NithinParser().parse_file(path)
        report = TruthVerifier().verify(parsed.translated_src)
        assert report.passed is True
        artifact = WasmEmitter().emit(parsed.translated_src, report=report)
        assert artifact.wasm_bytes.startswith(b"\x00asm\x01\x00\x00\x00")
        assert len(artifact.signatures) >= 2

        wasm_file = tmp_path / f"{fname}.wasm"
        wasm_file.write_bytes(artifact.wasm_bytes)

        node_bin = shutil.which("node")
        if node_bin:
            if fname == "verified_telugu.nl":
                js = (
                    "const fs=require('fs');"
                    "WebAssembly.instantiate(fs.readFileSync(process.argv[1])).then(({instance})=>{"
                    "const e=instance.exports;"
                    "console.log(JSON.stringify([e.safe_div(20,4), e.non_negative_abs(-42), e.withdraw(1000,350)]));"
                    "});"
                )
                proc = subprocess.run([node_bin, "-e", js, str(wasm_file)], capture_output=True, text=True, check=True)
                assert json.loads(proc.stdout.strip()) == [5, 42, 650]
            else:
                js = (
                    "const fs=require('fs');"
                    "WebAssembly.instantiate(fs.readFileSync(process.argv[1])).then(({instance})=>{"
                    "const e=instance.exports;"
                    "console.log(JSON.stringify([e.sum_to_n(10), e.countdown_safe(5)]));"
                    "});"
                )
                proc = subprocess.run([node_bin, "-e", js, str(wasm_file)], capture_output=True, text=True, check=True)
                assert json.loads(proc.stdout.strip()) == [55, 0]


def test_truth_healer_repairs_verified_bug_demo():
    bug_path = os.path.join(EXAMPLES_DIR, "verified_bug_demo.nl")
    raw = open(bug_path, "r", encoding="utf-8").read()

    for strategy in ("contract", "code"):
        heal_res = TruthHealer().heal(raw, max_iters=4, strategy=strategy, filepath=bug_path)
        assert heal_res.healed is True, f"Heal failed for strategy={strategy}: {heal_res.report}"
        assert heal_res.report is not None and heal_res.report.passed is True
        assert all(fn.status == "PROVED" for fn in heal_res.report.functions)

        # Confirm healed source parses and verifies independently
        re_parsed = NithinParser().parse(heal_res.healed_source)
        assert re_parsed.success
        re_report = TruthVerifier().verify(re_parsed.translated_src)
        assert re_report.passed is True


def test_cli_emit_wasm_and_heal(tmp_path):
    runner = CliRunner()
    loop_path = os.path.join(EXAMPLES_DIR, "verified_loop_proof.nl")
    out_wasm = tmp_path / "loop.wasm"

    res_wasm = runner.invoke(main, ["emit-wasm", loop_path, "-o", str(out_wasm)])
    assert res_wasm.exit_code == 0, res_wasm.output
    assert out_wasm.is_file()
    assert out_wasm.read_bytes().startswith(b"\x00asm\x01\x00\x00\x00")

    bug_path = os.path.join(EXAMPLES_DIR, "verified_bug_demo.nl")
    work_bug = tmp_path / "bug.nl"
    work_bug.write_text(open(bug_path, "r", encoding="utf-8").read(), encoding="utf-8")

    res_heal = runner.invoke(main, ["heal", str(work_bug), "--write"])
    assert res_heal.exit_code == 0, res_heal.output

    res_verify_after = runner.invoke(main, ["verify", str(work_bug)])
    assert res_verify_after.exit_code == 0, res_verify_after.output


def test_playground_http_api():
    server = create_playground_server(host="127.0.0.1", port=0)
    port = server.server_port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        base = f"http://127.0.0.1:{port}"

        def _post(path: str, body: dict) -> dict:
            req = urllib.request.Request(
                base + path,
                data=json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                assert resp.status == 200
                return json.loads(resp.read().decode("utf-8"))

        with urllib.request.urlopen(base + "/", timeout=5) as resp:
            assert resp.status == 200
            assert "NithinLang" in resp.read().decode("utf-8")

        bug_src = open(os.path.join(EXAMPLES_DIR, "verified_bug_demo.nl"), "r", encoding="utf-8").read()
        v_res = _post("/api/verify", {"source": bug_src})
        assert v_res["ok"] is True
        assert v_res["passed"] is False

        h_res = _post("/api/heal", {"source": bug_src, "strategy": "contract"})
        assert h_res["ok"] is True
        assert h_res["healed"] is True
        assert h_res["passed"] is True

        w_res = _post("/api/emit-wasm", {"source": h_res["healed_source"]})
        assert w_res["ok"] is True
        wasm_bytes = base64.b64decode(w_res["wasm_base64"])
        assert wasm_bytes.startswith(b"\x00asm\x01\x00\x00\x00")
    finally:
        server.shutdown()
        server.server_close()
