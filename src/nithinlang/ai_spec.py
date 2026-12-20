# src/nithinlang/ai_spec.py
"""
NithinLang Universal AI Reference Specification (Single Source of Truth)
========================================================================
Provides `NITHINLANG_AI_PROMPT` and generators for:
  - `skills/nithinlang/SKILL.md`
  - `AGENTS.md`
  - `CLAUDE.md`
  - `llms.txt`
so every AI model and coding agent writes valid, Z3-provable `.nl` code on the first try.
"""

from __future__ import annotations

import os
from typing import Dict


NITHINLANG_AI_PROMPT = """# NithinLang v3.1.0 — Universal AI Reference

Write formally verified, cross-platform programs in **English**, **Telugu**, or **Hindi** using NithinLang (`.nl`) that pass Z3 verification (`nithin verify`) and compile to **C99**, **ESP32/Arduino**, and **WebAssembly (`.wasm`)**.

## 1. Mandatory File Envelope

Every `.nl` file MUST follow this exact structure:
- Line 1: `nithin`
- Line 2: `lang+ english` (or `lang+ telugu` or `lang+ hindi`)
- Last line: `end nithin`

Never omit `nithin`, `lang+ <language>`, or `end nithin`.

## 2. Exact Keyword Reference

### Contract Clauses (inside functions or `while` loops)

| Meaning | English | Telugu | Hindi |
|---|---|---|---|
| Precondition | `requires` | `avasaram` | `shart` |
| Postcondition | `ensures` | `haami` | `vaada` |
| Invariant | `invariant` | `sthiram` | `niyam` |
| Termination Variant | `decreases` | `taggutundi` | `ghatata` |

### Core Language Keywords

| Concept | English | Telugu | Hindi |
|---|---|---|---|
| Function / Return | `def` / `return` | `cheyyandi` / `tiskonu` | `kaam` / `wapas` |
| Branching | `if` / `elif` / `else` | `ayithe` / `mariyu` / `lekapothe` | `agar` / `ya_agar` / `warna` |
| While Loop | `while` | `varaku` | `jabtak` |
| Logic | `and` / `or` / `not` | `mariyu_kuda` / `leda` / `kadu` | `aur` / `ya` / `nahi` |
| Output | `print` | `raayi` | `likho` |
| Booleans / None | `True` / `False` / `None` | `nijam` / `abaddham` / `shunyam` | `sach` / `jhooth` / `khali` |

- Use `result` inside `ensures` / `haami` / `vaada` to refer to the function's return value.

## 3. Rules So Code Never Fails Z3 or WASM

1. **Satisfiable `requires`**: Never write contradictory `requires` (e.g., `x > 10` and `x < 5`). Vacuous preconditions fail verification (`FAILED: Vacuous/contradictory requires`).
2. **Guard all divisors & indices**: Any `/` (`f64`), `//`, or `%` requires proof that the divisor is non-zero (`b != 0` via `requires` or an `if b == 0:` guard). List indexing requires `0 <= idx < len(arr)`.
3. **`BitVec-32` WASM / ESP32 safety (`nithin emit-wasm` default)**:
   - Guard `+`, `-`, `*` operands against signed 32-bit overflow/underflow (e.g., `requires a >= -1000000 and a <= 1000000`).
   - Guard unary negation `-x` against `INT32_MIN` (`requires x > -2147483648`).
   - Guard `INT_MIN // -1` (e.g., `b > 0` or `a > -2147483648`).
   - Keep `while`-loop invariants **linear** (constant multipliers like `1000 * i`, not `i * i`) when targeting `BitVec-32`.
4. **Division semantics**: `//` and `%` model Python floor division in unbounded `Int` mode (`nithin verify` / `nithin run`), and hardware signed truncation toward zero (`bvsdiv`/`bvsrem`) in `BitVec-32/64` mode matching C99 `/` and WASM `i32.div_s`/`i32.rem_s`.
5. **Loop verification**: Every `while` loop MUST declare `invariant` (`sthiram`/`niyam`) inside the loop body, plus `decreases` (`taggutundi`/`ghatata`) to prove termination.
6. **Modular calls, no recursion**: Functions may call earlier contracted functions in the same `.nl` file; direct recursion is `UNSUPPORTED` — use iterative `while` loops instead.

## 4. Verification & Compilation Workflow

```bash
# 1. Verify contracts & safety (or add --bitvec 32 for 32-bit overflow checks)
nithin verify path/to/file.nl
nithin verify path/to/file.nl --bitvec 32

# 2. If FAILED, inspect the exact Z3 counterexample or auto-heal:
nithin heal path/to/file.nl --strategy contract --write

# 3. Export tamper-evident SHA-256 certificate & run gated:
nithin verify path/to/file.nl --cert
nithin run path/to/file.nl --verify

# 4. Compile verified code to C99, ESP32/Arduino header, or WebAssembly (.wasm):
nithin emit-c path/to/file.nl --esp32
nithin emit-wasm path/to/file.nl
```

## 5. Gold-Standard Examples (Pass Both `nithin verify --bitvec 32` & `nithin emit-wasm`)

### English Example

```nithinlang
nithin
lang+ english

def safe_margin(revenue, cost):
    requires revenue >= 0 and revenue <= 1000000
    requires cost >= 0 and cost <= revenue
    ensures result >= 0 and result <= 1000000
    return revenue - cost

def safe_ratio(total, count):
    requires total >= -1000000 and total <= 1000000
    requires count > 0 and count <= 1000000
    return total // count

print(safe_margin(500, 200), safe_ratio(100, 4))

end nithin
```

### Telugu Example (Inter-Procedural + Verified Loop + Termination)

```nithinlang
nithin
lang+ telugu

cheyyandi clamp_pwm(val):
    haami result >= 0 mariyu_kuda result <= 255
    ayithe val < 0:
        tiskonu 0
    ayithe val > 255:
        tiskonu 255
    tiskonu val

cheyyandi sum_clamped(n):
    avasaram n >= 0 mariyu_kuda n <= 1000
    haami result >= n mariyu_kuda result <= 1000 * n
    i = 0
    total = 0
    varaku i < n:
        sthiram i >= 0 mariyu_kuda i <= n mariyu_kuda total >= i mariyu_kuda total <= 1000 * i
        taggutundi n - i
        i = i + 1
        total = total + i
    tiskonu total

raayi(clamp_pwm(300), sum_clamped(10))

end nithin
```
"""


def render_skill_md() -> str:
    """Render skills/nithinlang/SKILL.md from the canonical AI spec."""
    frontmatter = (
        "---\n"
        "name: nithinlang\n"
        "description: Write, formally verify (Z3 Truth Layer with loop invariants, "
        "termination, and BitVec overflow checks), self-heal, certify, and compile "
        "NithinLang (.nl) programs to C99/ESP32 or WebAssembly (.wasm).\n"
        "---\n\n"
    )
    return frontmatter + NITHINLANG_AI_PROMPT.lstrip()


def render_agents_md() -> str:
    """Render AGENTS.md from the canonical AI spec."""
    header = (
        "# AGENTS.md — NithinLang Coding Agent Instructions\n\n"
        "Follow this specification whenever creating, editing, verifying, or compiling `.nl` files.\n\n"
    )
    return header + NITHINLANG_AI_PROMPT.lstrip()


def render_claude_md() -> str:
    """Render CLAUDE.md from the canonical AI spec."""
    header = (
        "# CLAUDE.md — Claude Code Instructions for NithinLang\n\n"
        "Follow this specification whenever writing, verifying, healing, or compiling `.nl` files.\n\n"
    )
    return header + NITHINLANG_AI_PROMPT.lstrip()


def render_llms_txt() -> str:
    """Render llms.txt from the canonical AI spec."""
    header = (
        "# NithinLang\n\n"
        "> Zero-Cloud, Multi-Lingual, Formally-Verified Programming Language (English/Telugu/Hindi) "
        "with Z3 Truth Layer, Closed-Loop Self-Healing, C99/ESP32 & WebAssembly Codegen.\n\n"
    )
    return header + NITHINLANG_AI_PROMPT.lstrip()


def install_ai_files(target_dir: str, include_claude_and_llms: bool = False) -> Dict[str, str]:
    """
    Write AI discovery files into `target_dir` from the single source of truth.
    By default writes `skills/nithinlang/SKILL.md` and `AGENTS.md` (used by `nithin init-ai`).
    """
    abs_dir = os.path.abspath(target_dir)
    skill_path = os.path.join(abs_dir, "skills", "nithinlang", "SKILL.md")
    agents_path = os.path.join(abs_dir, "AGENTS.md")

    os.makedirs(os.path.dirname(skill_path), exist_ok=True)
    with open(skill_path, "w", encoding="utf-8") as fh:
        fh.write(render_skill_md())
    with open(agents_path, "w", encoding="utf-8") as fh:
        fh.write(render_agents_md())

    written: Dict[str, str] = {
        "skill": skill_path,
        "agents": agents_path,
    }

    if include_claude_and_llms:
        claude_path = os.path.join(abs_dir, "CLAUDE.md")
        llms_path = os.path.join(abs_dir, "llms.txt")
        with open(claude_path, "w", encoding="utf-8") as fh:
            fh.write(render_claude_md())
        with open(llms_path, "w", encoding="utf-8") as fh:
            fh.write(render_llms_txt())
        written["claude"] = claude_path
        written["llms"] = llms_path

    return written


__all__ = [
    "NITHINLANG_AI_PROMPT",
    "render_skill_md",
    "render_agents_md",
    "render_claude_md",
    "render_llms_txt",
    "install_ai_files",
]
