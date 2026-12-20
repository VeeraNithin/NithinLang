# src/nithinlang/wasm_emitter.py
"""
NithinLang Zero-Dependency Verified WebAssembly Binary Compiler
===============================================================
Compiles formally verified NithinLang functions directly into spec-compliant
WebAssembly 1.0 binary (.wasm) bytes in pure Python (no clang, no emcc).

Note on Integer Division Semantics:
  WebAssembly `i32.div_s` / `i32.rem_s` (and `i64.div_s` / `i64.rem_s`) truncate
  toward zero, matching Z3 fixed-width `BitVec` (`bvsdiv` / `bvsrem`) semantics
  and C99 `/` / `%` (including `INT_MIN / -1` trap protection).
"""

from __future__ import annotations

import ast
import struct
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from nithinlang.verifier import (
    TruthVerifier,
    VerificationReport,
    _extract_contract_call,
    _uses_real_arithmetic,
)


class WasmEmissionError(ValueError):
    """Raised when WASM compilation is blocked by verification or unsupported AST."""


# WebAssembly value types
WASM_I32 = 0x7F
WASM_I64 = 0x7E
WASM_F64 = 0x7C
WASM_VOID = 0x40

_TYPE_NAMES = {
    WASM_I32: "i32",
    WASM_I64: "i64",
    WASM_F64: "f64",
}


@dataclass
class WasmFunctionSignature:
    """Signature metadata for an exported WebAssembly function."""
    name        : str
    param_names : List[str]
    param_types : List[str]
    return_type : str


@dataclass
class WasmArtifact:
    """Result returned by WasmEmitter.emit()."""
    wasm_bytes : bytes
    signatures : List[WasmFunctionSignature]
    elapsed_ms : float


def _uleb128(n: int) -> bytes:
    """Encode a non-negative integer as unsigned LEB128."""
    if n < 0:
        raise ValueError(f"Unsigned LEB128 requires n >= 0, got {n}")
    out = bytearray()
    while True:
        byte = n & 0x7F
        n >>= 7
        if n == 0:
            out.append(byte)
            break
        out.append(byte | 0x80)
    return bytes(out)


def _sleb128(n: int) -> bytes:
    """Encode a signed integer as signed LEB128."""
    out = bytearray()
    more = True
    while more:
        byte = n & 0x7F
        n >>= 7
        if (n == 0 and (byte & 0x40) == 0) or (n == -1 and (byte & 0x40) != 0):
            more = False
        else:
            byte |= 0x80
        out.append(byte)
    return bytes(out)


def _section(sec_id: int, payload: bytes) -> bytes:
    return bytes([sec_id]) + _uleb128(len(payload)) + payload


def _encode_str(text: str) -> bytes:
    raw = text.encode("utf-8")
    return _uleb128(len(raw)) + raw


class _FuncCompiler:
    """Compiles a single ast.FunctionDef into WASM body bytecode."""

    def __init__(
        self,
        func_def: ast.FunctionDef,
        val_type: int,
        func_index_map: Dict[str, int],
        func_type_map: Dict[str, Tuple[List[int], int]],
    ) -> None:
        self.func_def = func_def
        self.val_type = val_type
        self.func_index_map = func_index_map
        self.func_type_map = func_type_map
        self.locals_map: Dict[str, int] = {}
        self.local_types: List[int] = []  # excludes params
        self.param_count = len(func_def.args.args)
        for idx, arg in enumerate(func_def.args.args):
            self.locals_map[arg.arg] = idx
        self._temp_counter = 0
        self.code = bytearray()

    def _get_or_alloc_local(self, name: str, vtype: Optional[int] = None) -> int:
        if name in self.locals_map:
            return self.locals_map[name]
        idx = self.param_count + len(self.local_types)
        self.locals_map[name] = idx
        self.local_types.append(vtype if vtype is not None else self.val_type)
        return idx

    def _alloc_temp(self, vtype: Optional[int] = None) -> int:
        name = f"__tmp_{self._temp_counter}"
        self._temp_counter += 1
        return self._get_or_alloc_local(name, vtype)

    def compile(self) -> bytes:
        self._emit_stmts(self.func_def.body)
        # Ensure non-void functions satisfy WASM stack validation if all paths returned in if/else
        if not self.func_def.body or not isinstance(self.func_def.body[-1], ast.Return):
            self.code.append(0x00)  # unreachable
        self.code.append(0x0B)  # end

        # Group consecutive non-param local declarations
        groups: List[Tuple[int, int]] = []
        for lt in self.local_types:
            if groups and groups[-1][1] == lt:
                groups[-1] = (groups[-1][0] + 1, lt)
            else:
                groups.append((1, lt))

        locals_buf = bytearray(_uleb128(len(groups)))
        for cnt, vt in groups:
            locals_buf.extend(_uleb128(cnt))
            locals_buf.append(vt)

        body = bytes(locals_buf) + bytes(self.code)
        return _uleb128(len(body)) + body

    def _emit_stmts(self, stmts: List[ast.stmt]) -> None:
        for stmt in stmts:
            try:
                if _extract_contract_call(stmt) is not None:
                    continue
            except Exception:
                pass

            if isinstance(stmt, ast.Pass):
                continue

            if isinstance(stmt, ast.Expr):
                if isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str):
                    continue
                if isinstance(stmt.value, ast.Call) and isinstance(stmt.value.func, ast.Name):
                    if stmt.value.func.id == "print":
                        continue
                # Expression statement: evaluate and drop if non-void
                t = self._emit_expr(stmt.value)
                if t is not None:
                    self.code.append(0x1A)  # drop
                continue

            if isinstance(stmt, ast.Assign):
                if len(stmt.targets) != 1 or not isinstance(stmt.targets[0], ast.Name):
                    raise WasmEmissionError("WasmEmitter only supports single-variable assignments.")
                name = stmt.targets[0].id
                expr_t = self._emit_expr(stmt.value)
                idx = self._get_or_alloc_local(name, expr_t)
                self.code.append(0x21)  # local.set
                self.code.extend(_uleb128(idx))
                continue

            if isinstance(stmt, ast.AugAssign):
                if not isinstance(stmt.target, ast.Name):
                    raise WasmEmissionError("WasmEmitter only supports simple variable augmented assignments.")
                name = stmt.target.id
                if name not in self.locals_map:
                    raise WasmEmissionError(f"Undefined variable '{name}' in augmented assignment.")
                fake_binop = ast.BinOp(
                    left=ast.Name(id=name, ctx=ast.Load()),
                    op=stmt.op,
                    right=stmt.value,
                )
                expr_t = self._emit_expr(fake_binop)
                idx = self._get_or_alloc_local(name, expr_t)
                self.code.append(0x21)  # local.set
                self.code.extend(_uleb128(idx))
                continue

            if isinstance(stmt, ast.Return):
                if stmt.value is None:
                    raise WasmEmissionError("Bare 'return' without a value is not supported in WASM.")
                val_t = self._emit_expr(stmt.value)
                self._coerce_to(val_t, self.val_type)
                self.code.append(0x0F)  # return
                continue

            if isinstance(stmt, ast.If):
                self._emit_if_stmt(stmt)
                continue

            if isinstance(stmt, ast.While):
                if stmt.orelse:
                    raise WasmEmissionError("while-else is not supported in WASM emission.")
                # block (void) -> loop (void) -> cond -> i32.eqz -> br_if 1 -> body -> br 0 -> end -> end
                self.code.extend([0x02, WASM_VOID, 0x03, WASM_VOID])
                self._emit_cond(stmt.test)
                self.code.append(0x45)  # i32.eqz
                self.code.append(0x0D)  # br_if 1
                self.code.extend(_uleb128(1))
                self._emit_stmts(stmt.body)
                self.code.append(0x0C)  # br 0
                self.code.extend(_uleb128(0))
                self.code.extend([0x0B, 0x0B])
                continue

            raise WasmEmissionError(f"Unsupported statement for WASM emission: {type(stmt).__name__}")

    def _emit_if_stmt(self, node: ast.If) -> None:
        self._emit_cond(node.test)
        self.code.extend([0x04, WASM_VOID])  # if (void)
        self._emit_stmts(node.body)
        if node.orelse:
            self.code.append(0x05)  # else
            if len(node.orelse) == 1 and isinstance(node.orelse[0], ast.If):
                self._emit_if_stmt(node.orelse[0])
            else:
                self._emit_stmts(node.orelse)
        self.code.append(0x0B)  # end

    def _emit_const(self, val: object, target_type: Optional[int] = None) -> int:
        vt = target_type or self.val_type
        if isinstance(val, bool):
            self.code.append(0x41)  # i32.const
            self.code.extend(_sleb128(1 if val else 0))
            return WASM_I32
        if isinstance(val, int):
            if vt == WASM_F64:
                self.code.append(0x44)
                self.code.extend(struct.pack("<d", float(val)))
                return WASM_F64
            if vt == WASM_I64:
                self.code.append(0x42)
                self.code.extend(_sleb128(val))
                return WASM_I64
            self.code.append(0x41)
            self.code.extend(_sleb128(val))
            return WASM_I32
        if isinstance(val, float):
            self.code.append(0x44)
            self.code.extend(struct.pack("<d", val))
            return WASM_F64
        raise WasmEmissionError(f"Unsupported WASM constant type: {type(val).__name__}")

    def _coerce_to(self, src_type: int, dst_type: int) -> None:
        if src_type == dst_type:
            return
        if src_type == WASM_I32 and dst_type == WASM_I64:
            self.code.append(0xAC)  # i64.extend_i32_s
        elif src_type == WASM_I64 and dst_type == WASM_I32:
            self.code.append(0xA7)  # i32.wrap_i64
        elif src_type == WASM_I32 and dst_type == WASM_F64:
            self.code.append(0xB7)  # f64.convert_i32_s
        elif src_type == WASM_I64 and dst_type == WASM_F64:
            self.code.append(0xB9)  # f64.convert_i64_s
        elif src_type == WASM_F64 and dst_type == WASM_I32:
            self.code.append(0xAA)  # i32.trunc_f64_s
        elif src_type == WASM_F64 and dst_type == WASM_I64:
            self.code.append(0xAE)  # i64.trunc_f64_s
        else:
            raise WasmEmissionError(f"Cannot coerce WASM type {src_type} to {dst_type}")

    def _emit_cond(self, node: ast.expr) -> None:
        """Emit an expression normalized to i32 (0 or 1)."""
        t = self._emit_expr(node)
        if t == WASM_I32:
            return
        if t == WASM_I64:
            # val != 0 -> i32
            self.code.append(0x42)
            self.code.extend(_sleb128(0))
            self.code.append(0x52)  # i64.ne
            return
        if t == WASM_F64:
            self.code.append(0x44)
            self.code.extend(struct.pack("<d", 0.0))
            self.code.append(0x62)  # f64.ne
            return
        raise WasmEmissionError("Invalid condition type for WASM.")

    def _emit_expr(self, node: ast.expr) -> int:
        if isinstance(node, ast.Constant):
            return self._emit_const(node.value)

        if isinstance(node, ast.Name):
            if node.id == "True":
                return self._emit_const(True)
            if node.id == "False":
                return self._emit_const(False)
            if node.id not in self.locals_map:
                raise WasmEmissionError(f"Undefined identifier '{node.id}' in WASM emission.")
            idx = self.locals_map[node.id]
            self.code.append(0x20)  # local.get
            self.code.extend(_uleb128(idx))
            if idx < self.param_count:
                return self.val_type
            return self.local_types[idx - self.param_count]

        if isinstance(node, ast.UnaryOp):
            if isinstance(node.op, ast.Not):
                self._emit_cond(node.operand)
                self.code.append(0x45)  # i32.eqz
                return WASM_I32
            if isinstance(node.op, ast.UAdd):
                return self._emit_expr(node.operand)
            if isinstance(node.op, ast.USub):
                if isinstance(node.operand, ast.Constant) and isinstance(node.operand.value, (int, float)) and not isinstance(node.operand.value, bool):
                    return self._emit_const(-node.operand.value)
                # 0 - operand (or f64.neg)
                tmp_pos = len(self.code)
                op_t = self._emit_expr(node.operand)
                if op_t == WASM_F64:
                    self.code.append(0x9A)  # f64.neg
                    return WASM_F64
                # Re-emit as 0 - expr using a temp local so stack order is right
                tmp_idx = self._alloc_temp(op_t)
                self.code.append(0x21)
                self.code.extend(_uleb128(tmp_idx))
                self._emit_const(0, target_type=op_t)
                self.code.append(0x20)
                self.code.extend(_uleb128(tmp_idx))
                self.code.append(0x6B if op_t == WASM_I32 else 0x7D)  # sub
                return op_t
            raise WasmEmissionError(f"Unsupported unary op for WASM: {type(node.op).__name__}")

        if isinstance(node, ast.BinOp):
            return self._emit_binop(node)

        if isinstance(node, ast.BoolOp):
            return self._emit_boolop(node)

        if isinstance(node, ast.Compare):
            return self._emit_compare(node)

        if isinstance(node, ast.IfExp):
            self._emit_cond(node.test)
            self.code.extend([0x04, self.val_type])  # if (val_type)
            t1 = self._emit_expr(node.body)
            self._coerce_to(t1, self.val_type)
            self.code.append(0x05)  # else
            t2 = self._emit_expr(node.orelse)
            self._coerce_to(t2, self.val_type)
            self.code.append(0x0B)  # end
            return self.val_type

        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            fname = node.func.id
            if fname == "abs" and len(node.args) == 1:
                t = self._emit_expr(node.args[0])
                if t == WASM_F64:
                    self.code.append(0x99)  # f64.abs
                    return WASM_F64
                tmp = self._alloc_temp(t)
                self.code.append(0x21)
                self.code.extend(_uleb128(tmp))
                self.code.append(0x20)
                self.code.extend(_uleb128(tmp))
                self._emit_const(0, target_type=t)
                self.code.append(0x48 if t == WASM_I32 else 0x53)  # lt_s
                self.code.extend([0x04, t])
                self._emit_const(0, target_type=t)
                self.code.append(0x20)
                self.code.extend(_uleb128(tmp))
                self.code.append(0x6B if t == WASM_I32 else 0x7D)
                self.code.append(0x05)
                self.code.append(0x20)
                self.code.extend(_uleb128(tmp))
                self.code.append(0x0B)
                return t

            if fname in ("min", "max") and len(node.args) == 2:
                t1 = self._emit_expr(node.args[0])
                tmp1 = self._alloc_temp(t1)
                self.code.append(0x21)
                self.code.extend(_uleb128(tmp1))
                t2 = self._emit_expr(node.args[1])
                self._coerce_to(t2, t1)
                tmp2 = self._alloc_temp(t1)
                self.code.append(0x21)
                self.code.extend(_uleb128(tmp2))

                self.code.append(0x20)
                self.code.extend(_uleb128(tmp1))
                self.code.append(0x20)
                self.code.extend(_uleb128(tmp2))
                if t1 == WASM_I32:
                    self.code.append(0x4C if fname == "min" else 0x4E)
                elif t1 == WASM_I64:
                    self.code.append(0x57 if fname == "min" else 0x59)
                else:
                    self.code.append(0x65 if fname == "min" else 0x66)
                self.code.extend([0x04, t1])
                self.code.append(0x20)
                self.code.extend(_uleb128(tmp1))
                self.code.append(0x05)
                self.code.append(0x20)
                self.code.extend(_uleb128(tmp2))
                self.code.append(0x0B)
                return t1

            if fname in self.func_index_map:
                callee_idx = self.func_index_map[fname]
                callee_params, callee_ret = self.func_type_map[fname]
                if len(node.args) != len(callee_params):
                    raise WasmEmissionError(f"Arity mismatch calling '{fname}()'")
                for arg_ast, expected_t in zip(node.args, callee_params):
                    actual_t = self._emit_expr(arg_ast)
                    self._coerce_to(actual_t, expected_t)
                self.code.append(0x10)  # call
                self.code.extend(_uleb128(callee_idx))
                return callee_ret

            raise WasmEmissionError(f"Unsupported function call '{fname}()' in WASM emission.")

        raise WasmEmissionError(f"Unsupported expression for WASM emission: {type(node).__name__}")

    def _emit_binop(self, node: ast.BinOp) -> int:
        if isinstance(node.op, ast.Div):
            lt = self._emit_expr(node.left)
            self._coerce_to(lt, WASM_F64)
            rt = self._emit_expr(node.right)
            self._coerce_to(rt, WASM_F64)
            self.code.append(0xA3)  # f64.div
            return WASM_F64

        lt = self._emit_expr(node.left)
        rt = self._emit_expr(node.right)

        # Promote to matching type
        target_t = WASM_F64 if (lt == WASM_F64 or rt == WASM_F64) else (WASM_I64 if (lt == WASM_I64 or rt == WASM_I64) else WASM_I32)
        if lt != target_t:
            # Need to coerce left before right on stack; save right in temp
            tmp_r = self._alloc_temp(rt)
            self.code.append(0x21)
            self.code.extend(_uleb128(tmp_r))
            self._coerce_to(lt, target_t)
            self.code.append(0x20)
            self.code.extend(_uleb128(tmp_r))
            self._coerce_to(rt, target_t)
        elif rt != target_t:
            self._coerce_to(rt, target_t)

        if isinstance(node.op, ast.Add):
            self.code.append({WASM_I32: 0x6A, WASM_I64: 0x7C, WASM_F64: 0xA0}[target_t])
            return target_t
        if isinstance(node.op, ast.Sub):
            self.code.append({WASM_I32: 0x6B, WASM_I64: 0x7D, WASM_F64: 0xA1}[target_t])
            return target_t
        if isinstance(node.op, ast.Mult):
            self.code.append({WASM_I32: 0x6C, WASM_I64: 0x7E, WASM_F64: 0xA2}[target_t])
            return target_t
        if isinstance(node.op, ast.FloorDiv):
            if target_t == WASM_F64:
                self.code.append(0xA3)  # f64.div
                self.code.append(0x8E)  # f64.floor
                return WASM_F64
            self.code.append(0x6D if target_t == WASM_I32 else 0x7F)  # div_s
            return target_t
        if isinstance(node.op, ast.Mod):
            if target_t == WASM_F64:
                raise WasmEmissionError("Modulo on f64 is not supported in WASM.")
            self.code.append(0x6F if target_t == WASM_I32 else 0x81)  # rem_s
            return target_t
        raise WasmEmissionError(f"Unsupported binary op for WASM: {type(node.op).__name__}")

    def _emit_boolop(self, node: ast.BoolOp) -> int:
        is_and = isinstance(node.op, ast.And)
        self._emit_cond(node.values[0])
        for val in node.values[1:]:
            self.code.extend([0x04, WASM_I32])  # if (i32)
            if is_and:
                self._emit_cond(val)
                self.code.extend([0x45, 0x45])  # normalize
                self.code.append(0x05)
                self.code.append(0x41)
                self.code.extend(_sleb128(0))
            else:
                self.code.append(0x41)
                self.code.extend(_sleb128(1))
                self.code.append(0x05)
                self._emit_cond(val)
                self.code.extend([0x45, 0x45])
            self.code.append(0x0B)  # end
        return WASM_I32

    def _emit_compare(self, node: ast.Compare) -> int:
        if len(node.ops) == 1:
            return self._emit_single_cmp(node.left, node.ops[0], node.comparators[0])

        # Chained comparison: a op1 b op2 c ...
        cur_ast = node.left
        parts_count = 0
        for op, comp in zip(node.ops, node.comparators):
            self._emit_single_cmp(cur_ast, op, comp)
            if parts_count > 0:
                self.code.append(0x71)  # i32.and
            parts_count += 1
            cur_ast = comp
        return WASM_I32

    def _emit_single_cmp(self, left_ast: ast.expr, op: ast.cmpop, right_ast: ast.expr) -> int:
        lt = self._emit_expr(left_ast)
        rt = self._emit_expr(right_ast)
        target_t = WASM_F64 if (lt == WASM_F64 or rt == WASM_F64) else (WASM_I64 if (lt == WASM_I64 or rt == WASM_I64) else WASM_I32)
        if lt != target_t:
            tmp_r = self._alloc_temp(rt)
            self.code.append(0x21)
            self.code.extend(_uleb128(tmp_r))
            self._coerce_to(lt, target_t)
            self.code.append(0x20)
            self.code.extend(_uleb128(tmp_r))
            self._coerce_to(rt, target_t)
        elif rt != target_t:
            self._coerce_to(rt, target_t)

        op_table = {
            ast.Eq:    {WASM_I32: 0x46, WASM_I64: 0x51, WASM_F64: 0x61},
            ast.NotEq: {WASM_I32: 0x47, WASM_I64: 0x52, WASM_F64: 0x62},
            ast.Lt:    {WASM_I32: 0x48, WASM_I64: 0x53, WASM_F64: 0x63},
            ast.Gt:    {WASM_I32: 0x4A, WASM_I64: 0x55, WASM_F64: 0x64},
            ast.LtE:   {WASM_I32: 0x4C, WASM_I64: 0x57, WASM_F64: 0x65},
            ast.GtE:   {WASM_I32: 0x4E, WASM_I64: 0x59, WASM_F64: 0x66},
        }
        op_map = op_table.get(type(op))
        if op_map is None:
            raise WasmEmissionError(f"Unsupported comparison op for WASM: {type(op).__name__}")
        self.code.append(op_map[target_t])
        return WASM_I32


class WasmEmitter:
    """
    Compiles verified NithinLang functions into standalone WebAssembly 1.0 (.wasm) bytes.
    """

    def emit(
        self,
        translated_src: str,
        report: Optional[VerificationReport] = None,
        bitvec: Optional[int] = 32,
        wasm_bits: Optional[int] = None,
        allow_unverified: bool = False,
    ) -> WasmArtifact:
        """
        Compile verified functions in `translated_src` to WebAssembly 1.0 binary bytes.

        Args:
            translated_src   : Python-compatible translated source from NithinParser.
            report           : Optional precomputed VerificationReport.
            bitvec           : Fixed-width signed BitVec verification width (32 default,
                               64 for i64, or None for unbounded Int verification).
            wasm_bits        : Optional explicit WASM integer type width (32 or 64).
                               Defaults to `bitvec` if 32/64, else 32.
            allow_unverified : Bypass verification gate (unsafe).
        """
        if bitvec not in (None, 32, 64):
            raise WasmEmissionError(f"Unsupported BitVec width '{bitvec}'. Expected None, 32, or 64.")
        if wasm_bits not in (None, 32, 64):
            raise WasmEmissionError(f"Unsupported WASM integer width '{wasm_bits}'. Expected None, 32, or 64.")

        if report is None and not allow_unverified:
            report = TruthVerifier().verify(translated_src, bitvec=bitvec)

        if not allow_unverified:
            if report is None:
                raise WasmEmissionError("Verification report is required unless allow_unverified=True.")
            if report.errors or not report.passed:
                details = list(report.errors)
                for fn in report.functions:
                    if fn.status == "FAILED":
                        details.append(f"  - {fn.name}(): {fn.message}")
                raise WasmEmissionError(
                    "WASM emission blocked by Truth Layer verification gate:\n" + "\n".join(details)
                )

        try:
            tree = ast.parse(translated_src, mode="exec")
        except SyntaxError as exc:
            raise WasmEmissionError(f"SyntaxError in translated source: {exc}") from exc

        func_defs = [s for s in tree.body if isinstance(s, ast.FunctionDef)]
        if not func_defs:
            raise WasmEmissionError("No function definitions found to emit to WASM.")

        effective_wasm_bits = wasm_bits if wasm_bits in (32, 64) else (bitvec if bitvec in (32, 64) else 32)
        int_wasm = WASM_I64 if effective_wasm_bits == 64 else WASM_I32
        func_index_map: Dict[str, int] = {fn.name: i for i, fn in enumerate(func_defs)}
        func_type_map: Dict[str, Tuple[List[int], int]] = {}
        signatures: List[WasmFunctionSignature] = []

        for fn in func_defs:
            is_real = _uses_real_arithmetic(fn)
            vt = WASM_F64 if is_real else int_wasm
            p_types = [vt for _ in fn.args.args]
            func_type_map[fn.name] = (p_types, vt)
            signatures.append(
                WasmFunctionSignature(
                    name=fn.name,
                    param_names=[a.arg for a in fn.args.args],
                    param_types=[_TYPE_NAMES[t] for t in p_types],
                    return_type=_TYPE_NAMES[vt],
                )
            )

        # Deduplicate type entries
        unique_types: List[Tuple[Tuple[int, ...], int]] = []
        type_indices: List[int] = []
        for fn in func_defs:
            p_types, ret_t = func_type_map[fn.name]
            sig_key = (tuple(p_types), ret_t)
            if sig_key not in unique_types:
                unique_types.append(sig_key)
            type_indices.append(unique_types.index(sig_key))

        # Section 1: Type section
        type_sec = bytearray(_uleb128(len(unique_types)))
        for p_tuple, ret_t in unique_types:
            type_sec.append(0x60)  # functype
            type_sec.extend(_uleb128(len(p_tuple)))
            type_sec.extend(p_tuple)
            type_sec.extend(_uleb128(1))  # single return value
            type_sec.append(ret_t)

        # Section 3: Function section
        func_sec = bytearray(_uleb128(len(type_indices)))
        for tidx in type_indices:
            func_sec.extend(_uleb128(tidx))

        # Section 7: Export section
        export_sec = bytearray(_uleb128(len(func_defs)))
        for fidx, fn in enumerate(func_defs):
            export_sec.extend(_encode_str(fn.name))
            export_sec.append(0x00)  # func export
            export_sec.extend(_uleb128(fidx))

        # Section 10: Code section
        code_sec = bytearray(_uleb128(len(func_defs)))
        for fn in func_defs:
            _, ret_t = func_type_map[fn.name]
            compiler = _FuncCompiler(fn, ret_t, func_index_map, func_type_map)
            code_sec.extend(compiler.compile())

        wasm_bytes = (
            b"\x00asm\x01\x00\x00\x00"
            + _section(1, bytes(type_sec))
            + _section(3, bytes(func_sec))
            + _section(7, bytes(export_sec))
            + _section(10, bytes(code_sec))
        )

        elapsed_ms = report.elapsed_ms if report is not None else 0.0
        return WasmArtifact(
            wasm_bytes=wasm_bytes,
            signatures=signatures,
            elapsed_ms=elapsed_ms,
        )


__all__ = [
    "WasmEmitter",
    "WasmEmissionError",
    "WasmArtifact",
    "WasmFunctionSignature",
]
