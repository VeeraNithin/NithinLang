---
name: nithinlang
description: Write, formally verify (Z3 Truth Layer with loop invariants, termination, and BitVec overflow checks), self-heal, certify, and compile NithinLang (.nl) programs to C99/ESP32 or WebAssembly (.wasm).
---

# NithinLang v3.0.0 Formal Verification & Compiler Skill

Use this workflow whenever writing, debugging, verifying, healing, or compiling `.nl` programs with NithinLang v3.0.0.

## 1. File Envelope & Language Syntax

Every `.nl` file must start with `nithin`, declare `lang+ <language>`, and end with `end nithin`:

- Supported languages: `english`, `telugu`, `hindi`
- Contract clauses:

| Meaning | English | Telugu | Hindi |
|---|---|---|---|
| Precondition | `requires` | `avasaram` | `shart` |
| Postcondition | `ensures` | `haami` | `vaada` |
| Invariant | `invariant` | `sthiram` | `niyam` |
| Loop Termination Variant | `decreases` | `taggutundi` | `ghatata` |

Other key tokens:
- Function / Return: `def` / `return` (English), `cheyyandi` / `tiskonu` (Telugu), `kaam` / `wapas` (Hindi)
- Loops & Branches: `while` / `if` / `elif` / `else` (English), `varaku` / `ayithe` / `mariyu` / `lekapothe` (Telugu), `jabtak` / `agar` / `ya_agar` / `warna` (Hindi)
- Logical ops: `and` / `or` / `not` (English), `mariyu_kuda` / `leda` / `kadu` (Telugu), `aur` / `ya` / `nahi` (Hindi)
- Booleans / None: `True` / `False` / `None` (English), `nijam` / `abaddham` / `shunyam` (Telugu), `sach` / `jhooth` / `khali` (Hindi)

## 2. AI Verification, Healing & Compilation Loop

1. **Write** the `.nl` file with explicit `requires` / `ensures` contracts (and `invariant` + `decreases` inside `while` loops).
2. **Verify** with Z3 (optionally checking 32/64-bit signed hardware overflow via `--bitvec`):
   ```bash
   nithin verify path/to/file.nl
   nithin verify path/to/file.nl --bitvec 32
   ```
3. **Inspect or Auto-Heal failures**:
   - Read the exact Z3 counterexample on failure, or run the closed-loop self-healer:
     ```bash
     nithin heal path/to/file.nl --strategy contract --write
     nithin heal path/to/file.nl --strategy code --write
     ```
   - Optionally ask a local LLM via `nithin verify path/to/file.nl --fix` or `nithin heal path/to/file.nl --llm`.
4. **Certify & Run**:
   ```bash
   nithin verify path/to/file.nl --cert
   nithin verify path/to/file.nl --check-cert path/to/file.nl.proof.json
   nithin run path/to/file.nl --verify
   ```
5. **Compile to Edge C99/ESP32 or WebAssembly (.wasm)** or launch the live browser IDE:
   ```bash
   nithin emit-c path/to/file.nl --esp32
   nithin emit-wasm path/to/file.nl --bitvec 32
   nithin playground
   ```

## 3. Examples

### English (Bounded 32-bit BitVec Addition)

```nithinlang
nithin
lang+ english

def safe_add32(a, b):
    requires a >= -1000000 and a <= 1000000
    requires b >= -1000000 and b <= 1000000
    ensures result == a + b
    return a + b

print(safe_add32(400, 20))

end nithin
```

### Telugu (Inductive Loop Proof + Termination)

```nithinlang
nithin
lang+ telugu

cheyyandi sum_to_n(n):
    avasaram n >= 0
    haami 2 * result == n * (n + 1)
    i = 0
    total = 0
    varaku i < n:
        sthiram i >= 0 mariyu_kuda i <= n mariyu_kuda 2 * total == i * (i + 1)
        taggutundi n - i
        i = i + 1
        total = total + i
    tiskonu total

raayi(sum_to_n(10))

end nithin
```
