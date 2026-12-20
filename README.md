# NithinLang v3.1.0 — The Neuro-Symbolic Verified Compiler

[![PyPI version](https://img.shields.io/pypi/v/nithinlang.svg)](https://pypi.org/project/nithinlang/3.1.0/)
[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)

### Watch the 76s Launch Demo

- **Full 1080p Narrated Demo**: [assets/nithinlang_v3_demo.mp4](assets/nithinlang_v3_demo.mp4) · [GitHub Release v3.1.0](https://github.com/VeeraNithin/NithinLang/releases/tag/v3.1.0)
- **PyPI v3.1.0**: https://pypi.org/project/nithinlang/3.1.0/

![NithinLang v3.1.0 Truth Layer & WASM Playground Demo](assets/nithinlang_v3_demo.gif)

**Zero-Cloud, Multi-Lingual, Formally-Verified Programming Language with Z3 Truth Layer, Self-Healing Repair, C99/ESP32 & Pure-Python WebAssembly (`.wasm`) Codegen**

NithinLang lets developers and AI agents write programs in **English**, **Telugu**, or **Hindi**, mathematically prove safety, loop invariants, termination, and 32/64-bit overflow freedom in milliseconds using **Z3**, auto-heal failing contracts (`nithin heal`), certify proofs with tamper-evident **SHA-256 certificates**, and compile directly to **C99**, **Arduino/ESP32**, or **WebAssembly (`.wasm`)**—cross-platform on Windows, Linux, and macOS.

---

## What's New in v3.0.0

- **Inductive `while`-Loop Invariant & Termination (`decreases`) Proofs**:
  - Proves base case, inductive step, and strict non-negative variant decrease (`decreases` / `taggutundi` / `ghatata`) to rule out infinite loops mathematically.
- **Hardware Fixed-Width `BitVec` Mode (`--bitvec 32|64`)**:
  - Detects signed 32-bit / 64-bit overflow, underflow, negation overflow, and `INT_MIN / -1` with exact counterexamples.
- **Zero-Dependency WebAssembly Binary Compiler (`nithin emit-wasm`)**:
  - Compiles verified `.nl` functions directly into spec-compliant WebAssembly 1.0 `.wasm` bytes in pure Python (`clang`/`emcc` not required).
- **Closed-Loop Self-Healing Verifier (`nithin heal`)**:
  - Automatically synthesizes missing `requires` preconditions (`--strategy contract`) or defensive guards (`--strategy code`) from Z3 counterexamples and only accepts repairs that pass `TruthVerifier`.
- **Interactive Browser Proof & WASM Playground (`nithin playground`)**:
  - Local zero-dependency web IDE on `http://127.0.0.1:8765` with live Z3 verification, one-click Auto-Heal, C99/ESP32 preview, and in-browser `WebAssembly.instantiate(...)` execution.

---

## How NithinLang Compares

| Capability | Traditional Unit Tests | Anthropic Rattle (Preview) | NithinLang v3.0.0 |
|---|---|---|---|
| Exhaustive input proofs (not just sample tests) | No (samples only) | Yes | Yes (Z3 SMT) |
| Multilingual contracts (English / Telugu / Hindi) | No | No (English/Rust-like) | Yes |
| Inductive `while` invariants + `decreases` termination | No | Partial / Research | Yes |
| Fixed-width 32/64-bit overflow proofs (`--bitvec`) | Runtime UB / wrap | Yes | Yes |
| Closed-loop self-healing (`nithin heal`) | No | No | Yes (offline + optional LLM) |
| Cross-platform (Windows / Linux / macOS) | Yes | x86-focused preview | Yes |
| Verified targets | Host runtime | Native x86 | Python/LLVM JIT, C99, ESP32, `.wasm` |
| Tamper-evident `.proof.json` certificates | No | No | Yes (SHA-256) |

---

## Quick Start

### Install

```bash
# Fast core install (Truth Layer Z3 verifier + Self-Healer + WASM/C99/ESP32 + Playground)
pip install nithinlang

# Full install with optional ML, 2D Game Engine, LLVM JIT, and Local AI extras
pip install "nithinlang[all]"
```

Optional extras can also be installed individually: `nithinlang[jit]`, `nithinlang[ml]`, `nithinlang[game]`, `nithinlang[ai]`.

### Verify Loop Invariants, Termination & Emit WebAssembly

```bash
# Verify inductive loop invariants & termination in Telugu
nithin verify src/nithinlang/examples/verified_loop_proof.nl

# Check for 32-bit signed integer overflow / underflow
nithin verify src/nithinlang/examples/verified_esp32_motor.nl --bitvec 32

# Auto-heal a buggy file until Z3 reports ✓ PROVED
nithin heal src/nithinlang/examples/verified_bug_demo.nl --strategy contract

# Compile verified functions to standalone .wasm or ESP32 header
nithin emit-wasm src/nithinlang/examples/verified_loop_proof.nl
nithin emit-c src/nithinlang/examples/verified_esp32_motor.nl --esp32

# Export & verify a tamper-evident SHA-256 proof certificate
nithin verify src/nithinlang/examples/verified_loop_proof.nl --cert
nithin verify src/nithinlang/examples/verified_loop_proof.nl --check-cert src/nithinlang/examples/verified_loop_proof.nl.proof.json

# Launch the interactive browser Proof & WASM Playground
nithin playground
```

---

## Contract Keywords

| Meaning | English | Telugu | Hindi |
|---|---|---|---|
| Precondition | `requires` | `avasaram` | `shart` |
| Postcondition | `ensures` | `haami` | `vaada` |
| Invariant | `invariant` | `sthiram` | `niyam` |
| Termination Variant | `decreases` | `taggutundi` | `ghatata` |

---

## Running Tests

```bash
pytest -v
```

Licensed under the **Apache License 2.0** (see [LICENSE](LICENSE)).
