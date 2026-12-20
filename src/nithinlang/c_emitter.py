# src/nithinlang/c_emitter.py
"""
NithinLang Verified C99 / ESP32 Code Emitter
============================================
Transpiles formally verified NithinLang functions into standalone,
zero-dependency C99 or Arduino/ESP32-ready embedded headers/sources.

Note on Integer Division Semantics:
  C99 `/` and `%` on signed integers truncate toward zero, matching Z3
  fixed-width `BitVec` (`--bitvec 32|64`) semantics (`bvsdiv` / `bvsrem`).
"""

from __future__ import annotations

import ast
import hashlib
from typing import Dict, List, Optional, Set, Tuple

from nithinlang.verifier import (
    TruthVerifier,
    VerificationReport,
    _extract_contract_call,
    _uses_real_arithmetic,
)


class CEmissionError(ValueError):
    """Raised when C emission is blocked by failed verification or unsupported AST."""


def _c_types(use_real: bool, esp32: bool) -> Tuple[str, str]:
    """Return (int_type, float_type) for the target mode."""
    if esp32:
        return ("int32_t", "float")
    return ("int64_t", "double")


def _infer_func_c_type(func_def: ast.FunctionDef, esp32: bool) -> str:
    """Infer C return/parameter base type for a function."""
    int_t, real_t = _c_types(False, esp32)
    if isinstance(func_def.returns, ast.Name):
        if func_def.returns.id == "bool":
            return "bool"
        if func_def.returns.id == "float":
            return real_t
        if func_def.returns.id == "int":
            return int_t
    return real_t if _uses_real_arithmetic(func_def) else int_t


def _infer_param_c_type(arg: ast.arg, default_type: str, esp32: bool) -> str:
    int_t, real_t = _c_types(False, esp32)
    if isinstance(arg.annotation, ast.Name):
        if arg.annotation.id == "bool":
            return "bool"
        if arg.annotation.id == "float":
            return real_t
        if arg.annotation.id == "int":
            return int_t
    return default_type


def _collect_nested_assigns(stmts: List[ast.stmt], in_nested: bool = False) -> Set[str]:
    """Collect variable names assigned inside if/while blocks so they are hoisted."""
    hoisted: Set[str] = set()
    for stmt in stmts:
        if isinstance(stmt, ast.Assign):
            if in_nested:
                for tgt in stmt.targets:
                    if isinstance(tgt, ast.Name):
                        hoisted.add(tgt.id)
        elif isinstance(stmt, ast.If):
            hoisted |= _collect_nested_assigns(stmt.body, in_nested=True)
            hoisted |= _collect_nested_assigns(stmt.orelse, in_nested=True)
        elif isinstance(stmt, ast.While):
            hoisted |= _collect_nested_assigns(stmt.body, in_nested=True)
            hoisted |= _collect_nested_assigns(stmt.orelse, in_nested=True)
    return hoisted


def _collect_contracts(func_def: ast.FunctionDef) -> List[str]:
    """Extract human-readable contract strings for C doc-comments."""
    parts: List[str] = []
    for stmt in func_def.body:
        try:
            c = _extract_contract_call(stmt)
        except Exception:
            continue
        if c is not None:
            kind, expr_str, _ = c
            parts.append(f"{kind}: {expr_str}")
    return parts


class CEmitter:
    """
    Emits clean, standalone C99 or ESP32/Arduino-compatible code from verified
    NithinLang translated Python ASTs.
    """

    def emit(
        self,
        translated_src: str,
        raw_source: str = "",
        report: Optional[VerificationReport] = None,
        esp32: bool = False,
        allow_unverified: bool = False,
        source_name: str = "program.nl",
    ) -> str:
        """
        Emit C99 (or ESP32/Arduino C/C++ header) source for functions in `translated_src`.

        Raises:
            CEmissionError: If verification fails (unless `allow_unverified=True`)
                            or if unsupported constructs are encountered.
        """
        if report is None and not allow_unverified:
            report = TruthVerifier().verify(translated_src)

        if not allow_unverified:
            if report is None:
                raise CEmissionError("Verification report is required unless allow_unverified=True.")
            if report.errors or not report.passed:
                details: List[str] = list(report.errors)
                for fn in report.functions:
                    if fn.status == "FAILED":
                        details.append(f"  - {fn.name}(): {fn.message}")
                detail_str = "\n".join(details) if details else "Verification failed."
                raise CEmissionError(
                    f"C emission blocked by Truth Layer verification gate:\n{detail_str}"
                )

        try:
            tree = ast.parse(translated_src, mode="exec")
        except SyntaxError as exc:
            raise CEmissionError(f"SyntaxError in translated source: {exc}") from exc

        func_defs = [s for s in tree.body if isinstance(s, ast.FunctionDef)]
        if not func_defs:
            raise CEmissionError("No function definitions found to emit to C.")

        status_map: Dict[str, str] = {}
        if report is not None:
            for fn in report.functions:
                status_map[fn.name] = fn.status

        sha_src = raw_source if raw_source else translated_src
        source_sha256 = hashlib.sha256(sha_src.encode("utf-8")).hexdigest()
        elapsed_ms = report.elapsed_ms if report is not None else 0.0

        emitted_funcs: List[str] = []
        known_funcs: Set[str] = {fn.name for fn in func_defs}
        for fn in func_defs:
            fn_status = status_map.get(fn.name, "UNVERIFIED")
            emitted_funcs.append(
                self._emit_function(fn, fn_status, esp32=esp32, known_funcs=known_funcs)
            )

        return self._wrap_file(
            emitted_funcs=emitted_funcs,
            esp32=esp32,
            source_name=source_name,
            source_sha256=source_sha256,
            elapsed_ms=elapsed_ms,
            verified=not allow_unverified,
        )

    def _wrap_file(
        self,
        emitted_funcs: List[str],
        esp32: bool,
        source_name: str,
        source_sha256: str,
        elapsed_ms: float,
        verified: bool,
    ) -> str:
        from nithinlang import __version__
        gate_label = "VERIFIED (Truth Layer Z3)" if verified else "UNVERIFIED (--unsafe-skip-verify)"
        lines: List[str] = [
            "/*",
            f" * Generated by NithinLang v{__version__} CEmitter ({'ESP32/Arduino' if esp32 else 'Standard C99'})",
            f" * Source      : {source_name}",
            f" * SHA-256     : {source_sha256}",
            f" * Truth Gate  : {gate_label}",
            f" * Proof Time  : {elapsed_ms:.2f} ms",
            " */",
            "",
        ]

        if esp32:
            guard = "NITHINLANG_VERIFIED_ESP32_H"
            lines.extend([
                f"#ifndef {guard}",
                f"#define {guard}",
                "",
                "#ifdef ARDUINO",
                "#include <Arduino.h>",
                "#endif",
                "#include <stdint.h>",
                "#include <stdbool.h>",
                "",
                "#ifdef __cplusplus",
                'extern "C" {',
                "#endif",
                "",
            ])
        else:
            lines.extend([
                "#include <stdint.h>",
                "#include <stdbool.h>",
                "",
            ])

        lines.append("\n\n".join(emitted_funcs))
        lines.append("")

        if esp32:
            lines.extend([
                "#ifdef __cplusplus",
                "}",
                "#endif",
                "",
                "#endif /* NITHINLANG_VERIFIED_ESP32_H */",
                "",
            ])

        return "\n".join(lines)

    def _emit_function(
        self,
        func_def: ast.FunctionDef,
        status: str,
        esp32: bool,
        known_funcs: Set[str],
    ) -> str:
        base_type = _infer_func_c_type(func_def, esp32)
        int_t, real_t = _c_types(False, esp32)
        is_real_fn = (base_type == real_t)

        params_c: List[str] = []
        declared: Set[str] = set()
        for arg in func_def.args.args:
            p_type = _infer_param_c_type(arg, real_t if is_real_fn else int_t, esp32)
            params_c.append(f"{p_type} {arg.arg}")
            declared.add(arg.arg)

        params_sig = ", ".join(params_c) if params_c else "void"
        contracts = _collect_contracts(func_def)

        out: List[str] = []
        if contracts:
            out.append(f"/* {status} {' | '.join(contracts)} */")
        else:
            out.append(f"/* {status} (safety-checked) */")
        out.append(f"{base_type} {func_def.name}({params_sig}) {{")

        hoisted = _collect_nested_assigns(func_def.body) - declared
        local_type = real_t if is_real_fn else int_t
        for var_name in sorted(hoisted):
            zero_lit = "0.0f" if (esp32 and is_real_fn) else ("0.0" if is_real_fn else "0")
            out.append(f"    {local_type} {var_name} = {zero_lit};")
            declared.add(var_name)

        self._emit_stmts(
            stmts=func_def.body,
            out=out,
            indent=1,
            declared=declared,
            local_type=local_type,
            is_real_fn=is_real_fn,
            esp32=esp32,
            known_funcs=known_funcs,
        )
        out.append("}")
        return "\n".join(out)

    def _emit_stmts(
        self,
        stmts: List[ast.stmt],
        out: List[str],
        indent: int,
        declared: Set[str],
        local_type: str,
        is_real_fn: bool,
        esp32: bool,
        known_funcs: Set[str],
    ) -> None:
        pad = "    " * indent
        for stmt in stmts:
            # Strip __nl_requires__ / __nl_ensures__ / __nl_invariant__ markers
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
                expr_c = self._emit_expr(stmt.value, is_real_fn, esp32, known_funcs)
                out.append(f"{pad}{expr_c};")
                continue

            if isinstance(stmt, ast.Assign):
                if len(stmt.targets) != 1 or not isinstance(stmt.targets[0], ast.Name):
                    raise CEmissionError("CEmitter only supports simple single-variable assignments.")
                name = stmt.targets[0].id
                val_c = self._emit_expr(stmt.value, is_real_fn, esp32, known_funcs)
                if name not in declared:
                    declared.add(name)
                    out.append(f"{pad}{local_type} {name} = {val_c};")
                else:
                    out.append(f"{pad}{name} = {val_c};")
                continue

            if isinstance(stmt, ast.AugAssign):
                if not isinstance(stmt.target, ast.Name):
                    raise CEmissionError("CEmitter only supports simple variable augmented assignments.")
                name = stmt.target.id
                op_str = self._augop_str(stmt.op)
                val_c = self._emit_expr(stmt.value, is_real_fn, esp32, known_funcs)
                out.append(f"{pad}{name} {op_str}= {val_c};")
                continue

            if isinstance(stmt, ast.Return):
                if stmt.value is None:
                    out.append(f"{pad}return;")
                else:
                    val_c = self._emit_expr(stmt.value, is_real_fn, esp32, known_funcs)
                    out.append(f"{pad}return {val_c};")
                continue

            if isinstance(stmt, ast.If):
                self._emit_if(stmt, out, indent, declared, local_type, is_real_fn, esp32, known_funcs, is_elif=False)
                continue

            if isinstance(stmt, ast.While):
                cond_c = self._emit_expr(stmt.test, is_real_fn, esp32, known_funcs)
                out.append(f"{pad}while ({cond_c}) {{")
                self._emit_stmts(stmt.body, out, indent + 1, declared, local_type, is_real_fn, esp32, known_funcs)
                out.append(f"{pad}}}")
                continue

            raise CEmissionError(f"Unsupported statement for C emission: {type(stmt).__name__}")

    def _emit_if(
        self,
        node: ast.If,
        out: List[str],
        indent: int,
        declared: Set[str],
        local_type: str,
        is_real_fn: bool,
        esp32: bool,
        known_funcs: Set[str],
        is_elif: bool,
    ) -> None:
        pad = "    " * indent
        cond_c = self._emit_expr(node.test, is_real_fn, esp32, known_funcs)
        prefix = f"{pad}}} else if" if is_elif else f"{pad}if"
        out.append(f"{prefix} ({cond_c}) {{")
        self._emit_stmts(node.body, out, indent + 1, declared, local_type, is_real_fn, esp32, known_funcs)

        if node.orelse:
            if len(node.orelse) == 1 and isinstance(node.orelse[0], ast.If):
                self._emit_if(
                    node.orelse[0], out, indent, declared, local_type, is_real_fn, esp32, known_funcs, is_elif=True
                )
            else:
                out.append(f"{pad}}} else {{")
                self._emit_stmts(node.orelse, out, indent + 1, declared, local_type, is_real_fn, esp32, known_funcs)
                out.append(f"{pad}}}")
        else:
            out.append(f"{pad}}}")

    def _emit_expr(
        self,
        node: ast.expr,
        is_real_fn: bool,
        esp32: bool,
        known_funcs: Set[str],
    ) -> str:
        if isinstance(node, ast.Constant):
            val = node.value
            if isinstance(val, bool):
                return "true" if val else "false"
            if isinstance(val, int):
                if is_real_fn:
                    return f"{val}.0f" if esp32 else f"{val}.0"
                return str(val)
            if isinstance(val, float):
                return f"{val}f" if esp32 else str(val)
            raise CEmissionError(f"Unsupported C constant type: {type(val).__name__}")

        if isinstance(node, ast.Name):
            if node.id == "True":
                return "true"
            if node.id == "False":
                return "false"
            return node.id

        if isinstance(node, ast.UnaryOp):
            op_c = self._emit_expr(node.operand, is_real_fn, esp32, known_funcs)
            if isinstance(node.op, ast.USub):
                return f"(-{op_c})"
            if isinstance(node.op, ast.UAdd):
                return f"(+{op_c})"
            if isinstance(node.op, ast.Not):
                return f"(!({op_c}))"
            raise CEmissionError(f"Unsupported unary op: {type(node.op).__name__}")

        if isinstance(node, ast.BinOp):
            l_c = self._emit_expr(node.left, is_real_fn, esp32, known_funcs)
            r_c = self._emit_expr(node.right, is_real_fn, esp32, known_funcs)
            if isinstance(node.op, ast.Add):
                return f"({l_c} + {r_c})"
            if isinstance(node.op, ast.Sub):
                return f"({l_c} - {r_c})"
            if isinstance(node.op, ast.Mult):
                return f"({l_c} * {r_c})"
            if isinstance(node.op, ast.Div):
                cast_t = "float" if esp32 else "double"
                return f"(({cast_t})({l_c}) / ({cast_t})({r_c}))"
            if isinstance(node.op, ast.FloorDiv):
                int_t = "int32_t" if esp32 else "int64_t"
                return f"(({int_t})({l_c}) / ({int_t})({r_c}))"
            if isinstance(node.op, ast.Mod):
                return f"({l_c} % {r_c})"
            raise CEmissionError(f"Unsupported binary op for C emission: {type(node.op).__name__}")

        if isinstance(node, ast.BoolOp):
            op_str = " && " if isinstance(node.op, ast.And) else " || "
            parts = [f"({self._emit_expr(v, is_real_fn, esp32, known_funcs)})" for v in node.values]
            return f"({op_str.join(parts)})"

        if isinstance(node, ast.Compare):
            cur = self._emit_expr(node.left, is_real_fn, esp32, known_funcs)
            parts: List[str] = []
            for op, comp in zip(node.ops, node.comparators):
                nxt = self._emit_expr(comp, is_real_fn, esp32, known_funcs)
                op_c = self._cmpop_str(op)
                parts.append(f"({cur} {op_c} {nxt})")
                cur = nxt
            return parts[0] if len(parts) == 1 else f"({' && '.join(parts)})"

        if isinstance(node, ast.IfExp):
            cond_c = self._emit_expr(node.test, is_real_fn, esp32, known_funcs)
            t_c = self._emit_expr(node.body, is_real_fn, esp32, known_funcs)
            f_c = self._emit_expr(node.orelse, is_real_fn, esp32, known_funcs)
            return f"(({cond_c}) ? ({t_c}) : ({f_c}))"

        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            fname = node.func.id
            args_c = [self._emit_expr(a, is_real_fn, esp32, known_funcs) for a in node.args]
            if fname == "abs" and len(args_c) == 1:
                a = args_c[0]
                return f"(({a}) < 0 ? -({a}) : ({a}))"
            if fname == "min" and len(args_c) == 2:
                return f"(({args_c[0]}) < ({args_c[1]}) ? ({args_c[0]}) : ({args_c[1]}))"
            if fname == "max" and len(args_c) == 2:
                return f"(({args_c[0]}) > ({args_c[1]}) ? ({args_c[0]}) : ({args_c[1]}))"
            if fname in known_funcs:
                return f"{fname}({', '.join(args_c)})"
            raise CEmissionError(f"Unsupported function call '{fname}()' in C emission.")

        raise CEmissionError(f"Unsupported expression for C emission: {type(node).__name__}")

    @staticmethod
    def _augop_str(op: ast.operator) -> str:
        mapping = {
            ast.Add: "+",
            ast.Sub: "-",
            ast.Mult: "*",
            ast.Div: "/",
            ast.FloorDiv: "/",
            ast.Mod: "%",
        }
        res = mapping.get(type(op))
        if res is None:
            raise CEmissionError(f"Unsupported augmented op: {type(op).__name__}")
        return res

    @staticmethod
    def _cmpop_str(op: ast.cmpop) -> str:
        mapping = {
            ast.Eq: "==",
            ast.NotEq: "!=",
            ast.Lt: "<",
            ast.LtE: "<=",
            ast.Gt: ">",
            ast.GtE: ">=",
        }
        res = mapping.get(type(op))
        if res is None:
            raise CEmissionError(f"Unsupported comparison op: {type(op).__name__}")
        return res


__all__ = ["CEmitter", "CEmissionError"]
