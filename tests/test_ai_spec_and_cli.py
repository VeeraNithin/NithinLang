# tests/test_ai_spec_and_cli.py
"""Tests for NithinLang v3.1.0 universal AI spec, discovery files, ai-prompt, and init-ai."""

from __future__ import annotations

import os
import re

from click.testing import CliRunner

from nithinlang.ai_spec import (
    NITHINLANG_AI_PROMPT,
    render_agents_md,
    render_claude_md,
    render_llms_txt,
    render_skill_md,
)
from nithinlang.cli import main
from nithinlang.dicts import load_language
from nithinlang.parser import NithinParser
from nithinlang.verifier import TruthVerifier
from nithinlang.wasm_emitter import WasmEmitter


REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def test_ai_spec_matches_telugu_and_hindi_dictionaries():
    telugu = load_language("telugu")
    hindi = load_language("hindi")
    for kw in ("avasaram", "haami", "sthiram", "taggutundi", "cheyyandi", "tiskonu", "nijam", "abaddham", "shunyam"):
        assert kw in telugu
        assert kw in NITHINLANG_AI_PROMPT
    for kw in ("shart", "vaada", "niyam", "ghatata", "kaam", "wapas", "sach", "jhooth", "khali"):
        assert kw in hindi
        assert kw in NITHINLANG_AI_PROMPT


def test_gold_standard_examples_in_ai_prompt_verify_and_emit_wasm():
    blocks = re.findall(r"```nithinlang\n(.*?)\n```", NITHINLANG_AI_PROMPT, flags=re.DOTALL)
    assert len(blocks) == 2
    for block in blocks:
        parsed = NithinParser().parse(block)
        assert parsed.success, parsed.errors
        rep = TruthVerifier().verify(parsed.translated_src, bitvec=32)
        assert rep.passed is True, rep.functions
        assert all(fn.status == "PROVED" for fn in rep.functions)
        art = WasmEmitter().emit(parsed.translated_src, report=rep, bitvec=32)
        assert art.wasm_bytes.startswith(b"\x00asm\x01\x00\x00\x00")


def test_root_ai_discovery_files_are_synced():
    expected = {
        os.path.join(REPO_ROOT, "skills", "nithinlang", "SKILL.md"): render_skill_md(),
        os.path.join(REPO_ROOT, "AGENTS.md"): render_agents_md(),
        os.path.join(REPO_ROOT, "CLAUDE.md"): render_claude_md(),
        os.path.join(REPO_ROOT, "llms.txt"): render_llms_txt(),
    }
    for path, content in expected.items():
        assert os.path.isfile(path), f"Missing {path}"
        with open(path, "r", encoding="utf-8") as fh:
            assert fh.read() == content, f"Out-of-sync file: {path}"


def test_cli_ai_prompt():
    runner = CliRunner()
    res = runner.invoke(main, ["ai-prompt"])
    assert res.exit_code == 0, res.output
    assert "NithinLang v3.1.0 — Universal AI Reference" in res.output
    assert "avasaram" in res.output
    assert "shart" in res.output
    # Ensure no CLI banner pollutes plain-text stdout
    assert "ENGINEERED BY NGI EMPIRE" not in res.output


def test_cli_init_ai(tmp_path):
    runner = CliRunner()
    res = runner.invoke(main, ["init-ai", "--dir", str(tmp_path)])
    assert res.exit_code == 0, res.output

    skill_path = tmp_path / "skills" / "nithinlang" / "SKILL.md"
    agents_path = tmp_path / "AGENTS.md"
    assert skill_path.is_file()
    assert agents_path.is_file()
    assert skill_path.read_text(encoding="utf-8") == render_skill_md()
    assert agents_path.read_text(encoding="utf-8") == render_agents_md()
