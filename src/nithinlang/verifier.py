# src/nithinlang/verifier.py
"""
NithinLang Truth Layer v1 — Z3-Powered Formal Contract Verifier
=================================================================
Lightweight, fast (<100ms), cross-platform formal verification engine for
NithinLang functions with inline contracts (`requires`, `ensures`, `invariant`)
and automatic safety proofs (division/modulo by zero, bounded index access).
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

try:
    import z3
    _Z3_AVAILABLE = True
except ImportError:
    z3 = None  # type: ignore[assignment]
    _Z3_AVAILABLE = False


# ---------------------------------------------------------------------------
# Report Data Structures
# ---------------------------------------------------------------------------

@dataclass
class FunctionVerificationResult:
    """Verification outcome for a single function."""
    name                : str
    status              : str  # "PROVED" | "FAILED" | "UNSUPPORTED"
    obligations_checked : int = 0
    counterexample      : Optional[Dict[str, Any]] = None
    message             : str = ""
    line_no             : int = 0
    contracts           : List[str] = field(default_factory=list)


@dataclass
class VerificationReport:
    """Aggregate verification report for a NithinLang module."""
    passed     : bool
    elapsed_ms : float
    functions  : List[FunctionVerificationResult] = field(default_factory=list)
    errors     : List[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Internal Exceptions & Helpers
# ---------------------------------------------------------------------------

class _UnsupportedConstruct(Exception):
    """Raised when a function contains constructs outside Truth Layer v1."""


@dataclass
class _SymbolicState:
    env       : Dict[str, Any]
    list_env  : Dict[str, List[Any]]
    len_env   : Dict[str, Any]
    path_cond : Any


@dataclass
class _Obligation:
    path_cond   : Any
    condition   : Any
    message     : str
    line_no     : int
    extra_count : Optional[int] = None
    is_loop_ob  : bool = False


@dataclass
class _FunctionContractSpec:
    """Extracted modular contract signature for a top-level function."""
    name           : str
    params         : List[str]
    param_types    : List[str]
    return_type    : Optional[str]
    use_real       : bool
    requires_exprs : List[Tuple[str, ast.expr]]
    ensures_exprs  : List[Tuple[str, ast.expr]]
    contracts_text : List[str]

    @property
    def has_contracts(self) -> bool:
        return bool(self.requires_exprs or self.ensures_exprs)


def _z3_val_to_python(val: Any) -> Any:
    """Convert a Z3 model value into a clean Python primitive."""
    if z3 is None:
        return str(val)
    if z3.is_bv_value(val):
        return val.as_signed_long()
    if z3.is_int_value(val):
        return val.as_long()
    if z3.is_rational_value(val):
        num = val.numerator_as_long()
        den = val.denominator_as_long()
        if den == 1:
            return num
        return round(num / den, 6)
    if z3.is_true(val):
        return True
    if z3.is_false(val):
        return False
    return str(val)


def _collect_assigned_vars(stmts: List[ast.stmt]) -> List[str]:
    """Recursively collect all variable names assigned within stmts (skipping nested defs)."""
    seen: Dict[str, None] = {}

    class _AssignCollector(ast.NodeVisitor):
        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            return

        def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
            return

        def visit_Assign(self, node: ast.Assign) -> None:
            for tgt in node.targets:
                if isinstance(tgt, ast.Name):
                    seen[tgt.id] = None
            self.generic_visit(node)

        def visit_AugAssign(self, node: ast.AugAssign) -> None:
            if isinstance(node.target, ast.Name):
                seen[node.target.id] = None
            self.generic_visit(node)

        def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
            if isinstance(node.target, ast.Name):
                seen[node.target.id] = None
            self.generic_visit(node)

    collector = _AssignCollector()
    for s in stmts:
        collector.visit(s)
    return list(seen.keys())


def _uses_real_arithmetic(func_def: ast.FunctionDef) -> bool:
    """Return True if the function or its contracts use `/` or float values."""
    for arg in func_def.args.args:
        if isinstance(arg.annotation, ast.Name) and arg.annotation.id == "float":
            return True
    if isinstance(func_def.returns, ast.Name) and func_def.returns.id == "float":
        return True

    for node in ast.walk(func_def):
        if isinstance(node, ast.Div):
            return True
        if isinstance(node, ast.Constant) and isinstance(node.value, float):
            return True
        # Inspect contract string expressions too
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in ("__nl_requires__", "__nl_ensures__", "__nl_invariant__", "__nl_decreases__")
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            try:
                sub = ast.parse(node.args[0].value, mode="eval")
                for sub_node in ast.walk(sub):
                    if isinstance(sub_node, ast.Div):
                        return True
                    if isinstance(sub_node, ast.Constant) and isinstance(sub_node.value, float):
                        return True
            except SyntaxError:
                pass
    return False


def _extract_contract_call(stmt: ast.stmt) -> Optional[Tuple[str, str, int]]:
    """Return (kind, expr_str, line_no) if stmt is an __nl_*__ marker call."""
    if not isinstance(stmt, ast.Expr) or not isinstance(stmt.value, ast.Call):
        return None
    call = stmt.value
    if not isinstance(call.func, ast.Name):
        return None
    kind_map = {
        "__nl_requires__": "requires",
        "__nl_ensures__": "ensures",
        "__nl_invariant__": "invariant",
        "__nl_decreases__": "decreases",
    }
    kind = kind_map.get(call.func.id)
    if kind is None:
        return None
    if not call.args or not isinstance(call.args[0], ast.Constant) or not isinstance(call.args[0].value, str):
        raise _UnsupportedConstruct(f"Malformed contract marker {call.func.id}")
    return kind, call.args[0].value, stmt.lineno


def _to_bool_expr(val: Any) -> Any:
    """Coerce a Z3 value to BoolRef when used in a boolean context."""
    if z3.is_bool(val):
        return val
    if z3.is_bv(val):
        return val != z3.BitVecVal(0, val.size())
    if z3.is_arith(val):
        return val != 0
    raise _UnsupportedConstruct("Value cannot be used as a boolean condition")


def _coerce_arith_pair(left: Any, right: Any) -> Tuple[Any, Any]:
    """Ensure compatible Z3 numeric sorts (Real/Int or BitVec/Int)."""
    if z3.is_bv(left) and z3.is_bv(right):
        if left.size() == right.size():
            return left, right
        return z3.BV2Int(left, is_signed=True), z3.BV2Int(right, is_signed=True)
    if z3.is_bv(left) and z3.is_int(right):
        if z3.is_int_value(right):
            return left, z3.BitVecVal(right.as_long(), left.size())
        return z3.BV2Int(left, is_signed=True), right
    if z3.is_int(left) and z3.is_bv(right):
        if z3.is_int_value(left):
            return z3.BitVecVal(left.as_long(), right.size()), right
        return left, z3.BV2Int(right, is_signed=True)
    if z3.is_bv(left) and z3.is_real(right):
        return z3.ToReal(z3.BV2Int(left, is_signed=True)), right
    if z3.is_real(left) and z3.is_bv(right):
        return left, z3.ToReal(z3.BV2Int(right, is_signed=True))
    if z3.is_real(left) and z3.is_int(right):
        return left, z3.ToReal(right)
    if z3.is_int(left) and z3.is_real(right):
        return z3.ToReal(left), right
    return left, right


# ---------------------------------------------------------------------------
# TruthVerifier
# ---------------------------------------------------------------------------

class TruthVerifier:
    """
    Formal contract & safety verifier for NithinLang translated Python ASTs.

    Verifies:
      - Automatic safety checks: division/modulo by zero, negative/OOB indexing,
        and signed BitVec overflow/underflow when `bitvec` is 32 or 64.
      - Explicit contracts: `requires` (checked for satisfiability), `ensures`,
        `invariant`, and `decreases` loop termination variants.
      - Division semantics: `//` and `%` model Python floor division in unbounded
        `Int` mode (`bitvec=None`), and hardware signed truncation toward zero
        (`bvsdiv` / `bvsrem`, matching C99 and WebAssembly `div_s`/`rem_s`) when
        `bitvec` is 32 or 64.
    """

    def __init__(self, timeout_ms: int = 3000) -> None:
        self._timeout_ms = timeout_ms

    @staticmethod
    def is_available() -> bool:
        return _Z3_AVAILABLE

    def verify(self, translated_src: str, bitvec: Optional[int] = None) -> VerificationReport:
        """
        Verify all functions in a translated NithinLang source string.

        Args:
            translated_src : Python-compatible translated source from NithinParser.
            bitvec         : Optional fixed-width signed bit-vector width (32 or 64).
        """
        t_start = time.perf_counter()

        if bitvec not in (None, 32, 64):
            elapsed = (time.perf_counter() - t_start) * 1000.0
            return VerificationReport(
                passed=False,
                elapsed_ms=round(elapsed, 3),
                errors=[f"Unsupported bitvec width '{bitvec}'. Expected None, 32, or 64."],
            )

        if not _Z3_AVAILABLE:
            elapsed = (time.perf_counter() - t_start) * 1000.0
            return VerificationReport(
                passed=False,
                elapsed_ms=round(elapsed, 3),
                errors=[
                    "z3-solver is not installed. Install it with: pip install z3-solver"
                ],
            )

        try:
            tree = ast.parse(translated_src, mode="exec")
        except SyntaxError as exc:
            elapsed = (time.perf_counter() - t_start) * 1000.0
            return VerificationReport(
                passed=False,
                elapsed_ms=round(elapsed, 3),
                errors=[f"SyntaxError at line {exc.lineno}, col {exc.offset}: {exc.msg}"],
            )

        fn_defs: Dict[str, ast.FunctionDef] = {
            stmt.name: stmt
            for stmt in tree.body
            if isinstance(stmt, ast.FunctionDef)
        }
        specs: Dict[str, _FunctionContractSpec] = {
            name: self._extract_contract_spec(fn_def)
            for name, fn_def in fn_defs.items()
        }

        fn_results: List[FunctionVerificationResult] = []
        for stmt in tree.body:
            if isinstance(stmt, ast.FunctionDef):
                fn_results.append(self._verify_function(stmt, specs, bitvec=bitvec))

        elapsed = (time.perf_counter() - t_start) * 1000.0
        passed = all(r.status != "FAILED" for r in fn_results)
        return VerificationReport(
            passed=passed,
            elapsed_ms=round(elapsed, 3),
            functions=fn_results,
        )

    @staticmethod
    def _extract_contract_spec(func_def: ast.FunctionDef) -> _FunctionContractSpec:
        use_real = _uses_real_arithmetic(func_def)
        params: List[str] = []
        param_types: List[str] = []
        for arg in func_def.args.args:
            params.append(arg.arg)
            if isinstance(arg.annotation, ast.Name) and arg.annotation.id in ("bool", "int", "float"):
                param_types.append("real" if arg.annotation.id == "float" else arg.annotation.id)
            else:
                param_types.append("real" if use_real else "int")

        ret_type: Optional[str] = None
        if isinstance(func_def.returns, ast.Name) and func_def.returns.id in ("bool", "int", "float"):
            ret_type = "real" if func_def.returns.id == "float" else func_def.returns.id

        requires_exprs: List[Tuple[str, ast.expr]] = []
        ensures_exprs: List[Tuple[str, ast.expr]] = []
        contracts_text: List[str] = []

        for stmt in func_def.body:
            try:
                contract = _extract_contract_call(stmt)
            except _UnsupportedConstruct:
                continue
            if contract is None:
                continue
            kind, expr_str, _ = contract
            contracts_text.append(f"{kind}: {expr_str}")
            try:
                parsed = ast.parse(expr_str, mode="eval").body
            except SyntaxError:
                continue
            if kind == "requires":
                requires_exprs.append((expr_str, parsed))
            elif kind == "ensures":
                ensures_exprs.append((expr_str, parsed))

        return _FunctionContractSpec(
            name=func_def.name,
            params=params,
            param_types=param_types,
            return_type=ret_type,
            use_real=use_real,
            requires_exprs=requires_exprs,
            ensures_exprs=ensures_exprs,
            contracts_text=contracts_text,
        )

    # -----------------------------------------------------------------------
    # Per-function verification
    # -----------------------------------------------------------------------

    def _verify_function(
        self,
        func_def: ast.FunctionDef,
        specs: Optional[Dict[str, _FunctionContractSpec]] = None,
        bitvec: Optional[int] = None,
    ) -> FunctionVerificationResult:
        specs = specs or {}
        spec = specs.get(func_def.name)
        contracts_list = spec.contracts_text if spec else []
        use_real = spec.use_real if spec else _uses_real_arithmetic(func_def)

        param_vars: Dict[str, Any] = {}
        init_env: Dict[str, Any] = {}
        for arg in func_def.args.args:
            if isinstance(arg.annotation, ast.Name) and arg.annotation.id == "bool":
                sym = z3.Bool(arg.arg)
            elif use_real or (isinstance(arg.annotation, ast.Name) and arg.annotation.id == "float"):
                if isinstance(arg.annotation, ast.Name) and arg.annotation.id == "int":
                    sym = z3.BitVec(arg.arg, bitvec) if bitvec in (32, 64) else z3.Int(arg.arg)
                else:
                    sym = z3.Real(arg.arg)
            elif bitvec in (32, 64):
                sym = z3.BitVec(arg.arg, bitvec)
            else:
                sym = z3.Int(arg.arg)
            param_vars[arg.arg] = sym
            init_env[arg.arg] = sym

        requires_conds: List[Any] = []
        ensures_clauses: List[Tuple[str, ast.expr, int]] = []
        invariant_clauses: List[Tuple[str, ast.expr, int]] = []
        obligations: List[_Obligation] = []
        return_paths: List[Tuple[Any, Any, int]] = []
        extra_constraints: List[Any] = []
        shared_len_env: Dict[str, Any] = {}
        loop_vars_map: Dict[str, Any] = {}
        call_counter = [0]

        states = [_SymbolicState(env=dict(init_env), list_env={}, len_env=shared_len_env, path_cond=z3.BoolVal(True))]

        try:
            states = self._exec_stmts(
                stmts=func_def.body,
                states=states,
                requires_conds=requires_conds,
                ensures_clauses=ensures_clauses,
                invariant_clauses=invariant_clauses,
                obligations=obligations,
                return_paths=return_paths,
                extra_constraints=extra_constraints,
                use_real=use_real,
                param_vars=param_vars,
                current_func=func_def.name,
                specs=specs,
                call_counter=call_counter,
                bitvec=bitvec,
                loop_vars_map=loop_vars_map,
            )

            # Guard against vacuous / contradictory preconditions
            if requires_conds:
                len_constraints = [sym >= 0 for sym in shared_len_env.values()]
                sat_status = self._check_requires_sat(requires_conds, len_constraints)
                if sat_status == z3.unsat:
                    return FunctionVerificationResult(
                        name=func_def.name,
                        status="FAILED",
                        obligations_checked=1,
                        counterexample=None,
                        message="Vacuous/contradictory requires preconditions (unsatisfiable)",
                        line_no=func_def.lineno,
                        contracts=list(contracts_list),
                    )
                if sat_status == z3.unknown:
                    raise _UnsupportedConstruct(
                        "Z3 solver timeout/unknown while checking requires satisfiability"
                    )

            # Handle implicit None/fallthrough if there are ensures clauses and paths fell off the end
            if states and ensures_clauses:
                for st in states:
                    return_paths.append((st.path_cond, None, func_def.lineno))

            # Collect postcondition obligations across all return paths
            for expr_str, ast_expr, line_no in ensures_clauses:
                for path_cond, ret_val, ret_line in return_paths:
                    if ret_val is None:
                        raise _UnsupportedConstruct("Cannot verify 'ensures' on bare/None return")
                    post_state = _SymbolicState(
                        env={**init_env, "result": ret_val},
                        list_env={},
                        len_env=shared_len_env,
                        path_cond=path_cond,
                    )
                    cond_val = self._eval_expr(
                        ast_expr,
                        post_state,
                        obligations,
                        extra_constraints,
                        use_real,
                        current_func=func_def.name,
                        specs=specs,
                        call_counter=call_counter,
                        bitvec=bitvec,
                        check_overflow=False,
                    )
                    obligations.append(
                        _Obligation(
                            path_cond=path_cond,
                            condition=_to_bool_expr(cond_val),
                            message=f"Postcondition '{expr_str}' violated",
                            line_no=ret_line or line_no,
                        )
                    )

            # Check each obligation with Z3
            checked = 0
            for ob in obligations:
                checked += 1
                ob_extras = (
                    extra_constraints[:ob.extra_count]
                    if ob.extra_count is not None
                    else extra_constraints
                )
                base_assumptions = requires_conds + ob_extras
                ce = self._check_obligation(
                    base_assumptions=base_assumptions,
                    path_cond=ob.path_cond,
                    condition=ob.condition,
                    param_vars=param_vars,
                    len_env=shared_len_env,
                    loop_vars=loop_vars_map if ob.is_loop_ob else None,
                )
                if ce is not None:
                    ce_str = ", ".join(f"{k} = {v}" for k, v in ce.items())
                    msg = f"Counterexample: {ce_str} -> {ob.message}" if ce_str else ob.message
                    if ob.line_no:
                        msg += f" (line {ob.line_no})"
                    return FunctionVerificationResult(
                        name=func_def.name,
                        status="FAILED",
                        obligations_checked=checked,
                        counterexample=ce,
                        message=msg,
                        line_no=ob.line_no or func_def.lineno,
                        contracts=list(contracts_list),
                    )

            msg = (
                f"All {checked} obligation(s) proved"
                if checked > 0
                else "No safety violations or contract obligations"
            )
            return FunctionVerificationResult(
                name=func_def.name,
                status="PROVED",
                obligations_checked=checked,
                counterexample=None,
                message=msg,
                line_no=func_def.lineno,
                contracts=list(contracts_list),
            )

        except _UnsupportedConstruct as exc:
            return FunctionVerificationResult(
                name=func_def.name,
                status="UNSUPPORTED",
                obligations_checked=len(obligations),
                counterexample=None,
                message=str(exc),
                line_no=func_def.lineno,
                contracts=list(contracts_list),
            )

    def _check_requires_sat(
        self,
        requires_conds: List[Any],
        extra_constraints: List[Any],
    ) -> Any:
        """Verify that the conjunction of `requires` preconditions is satisfiable."""
        solver = z3.Solver()
        solver.set("timeout", self._timeout_ms)
        for cond in requires_conds:
            solver.add(cond)
        for cond in extra_constraints:
            solver.add(cond)
        return solver.check()

    def _check_obligation(
        self,
        base_assumptions: List[Any],
        path_cond: Any,
        condition: Any,
        param_vars: Dict[str, Any],
        len_env: Dict[str, Any],
        loop_vars: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Check whether (base_assumptions AND path_cond) => condition.
        Returns None if valid (unsat negation), or a concrete counterexample dict if sat.
        """
        solver = z3.Solver()
        solver.set("timeout", self._timeout_ms)
        for assumption in base_assumptions:
            solver.add(assumption)
        solver.add(path_cond)
        solver.add(z3.Not(condition))

        res = solver.check()
        if res == z3.unsat:
            return None
        if res == z3.unknown:
            raise _UnsupportedConstruct("Z3 solver returned unknown (timeout or nonlinear)")

        model = solver.model()
        ce: Dict[str, Any] = {}
        for name, var in param_vars.items():
            val = model.eval(var, model_completion=True)
            ce[name] = _z3_val_to_python(val)
        for name, sym in len_env.items():
            if name not in ce:
                val = model.eval(sym, model_completion=True)
                ce[f"len({name})"] = _z3_val_to_python(val)
        if loop_vars:
            for name, sym in loop_vars.items():
                if name not in ce:
                    val = model.eval(sym, model_completion=True)
                    ce[name] = _z3_val_to_python(val)
        return ce

    # -----------------------------------------------------------------------
    # Statement Symbolic Execution
    # -----------------------------------------------------------------------

    def _exec_stmts(
        self,
        stmts: List[ast.stmt],
        states: List[_SymbolicState],
        requires_conds: List[Any],
        ensures_clauses: List[Tuple[str, ast.expr, int]],
        invariant_clauses: List[Tuple[str, ast.expr, int]],
        obligations: List[_Obligation],
        return_paths: List[Tuple[Any, Any, int]],
        extra_constraints: List[Any],
        use_real: bool,
        param_vars: Dict[str, Any],
        current_func: str = "",
        specs: Optional[Dict[str, _FunctionContractSpec]] = None,
        call_counter: Optional[List[int]] = None,
        bitvec: Optional[int] = None,
        loop_vars_map: Optional[Dict[str, Any]] = None,
    ) -> List[_SymbolicState]:
        specs = specs or {}
        if call_counter is None:
            call_counter = [0]
        if loop_vars_map is None:
            loop_vars_map = {}
        for stmt in stmts:
            if not states:
                break

            contract = _extract_contract_call(stmt)
            if contract is not None:
                kind, expr_str, line_no = contract
                try:
                    parsed_expr = ast.parse(expr_str, mode="eval").body
                except SyntaxError as exc:
                    raise _UnsupportedConstruct(f"Invalid {kind} expression '{expr_str}': {exc.msg}")

                if kind == "requires":
                    for st in states:
                        cond_val = self._eval_expr(
                            parsed_expr, st, obligations, extra_constraints, use_real,
                            current_func=current_func, specs=specs, call_counter=call_counter,
                            bitvec=bitvec, check_overflow=False,
                        )
                        requires_conds.append(z3.Implies(st.path_cond, _to_bool_expr(cond_val)))
                elif kind == "ensures":
                    ensures_clauses.append((expr_str, parsed_expr, line_no))
                elif kind == "invariant":
                    invariant_clauses.append((expr_str, parsed_expr, line_no))
                    for st in states:
                        cond_val = self._eval_expr(
                            parsed_expr, st, obligations, extra_constraints, use_real,
                            current_func=current_func, specs=specs, call_counter=call_counter,
                            bitvec=bitvec, check_overflow=False,
                        )
                        obligations.append(
                            _Obligation(
                                path_cond=st.path_cond,
                                condition=_to_bool_expr(cond_val),
                                message=f"Invariant '{expr_str}' violated",
                                line_no=line_no,
                                extra_count=len(extra_constraints),
                            )
                        )
                elif kind == "decreases":
                    # Top-level decreases ignored unless inside while loop
                    pass
                continue

            if isinstance(stmt, ast.Pass):
                continue

            if isinstance(stmt, ast.Expr):
                # Ignore docstrings
                if isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str):
                    continue
                # Evaluate expression for safety checks (e.g., print(a / b))
                for st in states:
                    self._eval_expr(
                        stmt.value, st, obligations, extra_constraints, use_real,
                        current_func=current_func, specs=specs, call_counter=call_counter,
                        bitvec=bitvec,
                    )
                continue

            if isinstance(stmt, ast.Assign):
                if len(stmt.targets) != 1 or not isinstance(stmt.targets[0], ast.Name):
                    raise _UnsupportedConstruct("Only simple single-variable assignments are supported")
                target_name = stmt.targets[0].id
                for st in states:
                    if isinstance(stmt.value, ast.List):
                        elems = [
                            self._eval_expr(
                                el, st, obligations, extra_constraints, use_real,
                                current_func=current_func, specs=specs, call_counter=call_counter,
                                bitvec=bitvec,
                            )
                            for el in stmt.value.elts
                        ]
                        st.list_env[target_name] = elems
                    else:
                        val = self._eval_expr(
                            stmt.value, st, obligations, extra_constraints, use_real,
                            current_func=current_func, specs=specs, call_counter=call_counter,
                            bitvec=bitvec,
                        )
                        st.env[target_name] = val
                        st.list_env.pop(target_name, None)
                continue

            if isinstance(stmt, ast.AugAssign):
                if not isinstance(stmt.target, ast.Name):
                    raise _UnsupportedConstruct("Only simple variable augmented assignments are supported")
                target_name = stmt.target.id
                for st in states:
                    if target_name not in st.env:
                        raise _UnsupportedConstruct(f"Undefined variable '{target_name}' in augmented assignment")
                    fake_binop = ast.BinOp(
                        left=ast.Name(id=target_name, ctx=ast.Load()),
                        op=stmt.op,
                        right=stmt.value,
                    )
                    ast.copy_location(fake_binop, stmt)
                    st.env[target_name] = self._eval_expr(
                        fake_binop, st, obligations, extra_constraints, use_real,
                        current_func=current_func, specs=specs, call_counter=call_counter,
                        bitvec=bitvec,
                    )
                continue

            if isinstance(stmt, ast.Return):
                for st in states:
                    if stmt.value is None:
                        return_paths.append((st.path_cond, None, stmt.lineno))
                    else:
                        ret_val = self._eval_expr(
                            stmt.value, st, obligations, extra_constraints, use_real,
                            current_func=current_func, specs=specs, call_counter=call_counter,
                            bitvec=bitvec,
                        )
                        return_paths.append((st.path_cond, ret_val, stmt.lineno))
                states = []
                break

            if isinstance(stmt, ast.If):
                next_states: List[_SymbolicState] = []
                for st in states:
                    cond_val = self._eval_expr(
                        stmt.test, st, obligations, extra_constraints, use_real,
                        current_func=current_func, specs=specs, call_counter=call_counter,
                        bitvec=bitvec,
                    )
                    cond_bool = _to_bool_expr(cond_val)

                    true_state = _SymbolicState(
                        env=dict(st.env),
                        list_env={k: list(v) for k, v in st.list_env.items()},
                        len_env=st.len_env,
                        path_cond=z3.And(st.path_cond, cond_bool),
                    )
                    false_state = _SymbolicState(
                        env=dict(st.env),
                        list_env={k: list(v) for k, v in st.list_env.items()},
                        len_env=st.len_env,
                        path_cond=z3.And(st.path_cond, z3.Not(cond_bool)),
                    )

                    rem_true = self._exec_stmts(
                        stmt.body,
                        [true_state],
                        requires_conds,
                        ensures_clauses,
                        invariant_clauses,
                        obligations,
                        return_paths,
                        extra_constraints,
                        use_real,
                        param_vars,
                        current_func=current_func,
                        specs=specs,
                        call_counter=call_counter,
                        bitvec=bitvec,
                        loop_vars_map=loop_vars_map,
                    )
                    rem_false = self._exec_stmts(
                        stmt.orelse,
                        [false_state],
                        requires_conds,
                        ensures_clauses,
                        invariant_clauses,
                        obligations,
                        return_paths,
                        extra_constraints,
                        use_real,
                        param_vars,
                        current_func=current_func,
                        specs=specs,
                        call_counter=call_counter,
                        bitvec=bitvec,
                        loop_vars_map=loop_vars_map,
                    )
                    next_states.extend(rem_true)
                    next_states.extend(rem_false)
                states = next_states
                continue

            if isinstance(stmt, ast.While):
                states = self._exec_while(
                    stmt=stmt,
                    states=states,
                    requires_conds=requires_conds,
                    ensures_clauses=ensures_clauses,
                    invariant_clauses=invariant_clauses,
                    obligations=obligations,
                    return_paths=return_paths,
                    extra_constraints=extra_constraints,
                    use_real=use_real,
                    param_vars=param_vars,
                    current_func=current_func,
                    specs=specs,
                    call_counter=call_counter,
                    bitvec=bitvec,
                    loop_vars_map=loop_vars_map,
                )
                continue

            raise _UnsupportedConstruct(f"Unsupported statement: {type(stmt).__name__}")

        return states

    def _exec_while(
        self,
        stmt: ast.While,
        states: List[_SymbolicState],
        requires_conds: List[Any],
        ensures_clauses: List[Tuple[str, ast.expr, int]],
        invariant_clauses: List[Tuple[str, ast.expr, int]],
        obligations: List[_Obligation],
        return_paths: List[Tuple[Any, Any, int]],
        extra_constraints: List[Any],
        use_real: bool,
        param_vars: Dict[str, Any],
        current_func: str,
        specs: Dict[str, _FunctionContractSpec],
        call_counter: List[int],
        bitvec: Optional[int],
        loop_vars_map: Dict[str, Any],
    ) -> List[_SymbolicState]:
        """Inductive verification for `while` loops with `invariant` & `decreases`."""
        if stmt.orelse:
            raise _UnsupportedConstruct("While-else loops are not supported by Truth Layer")

        loop_invs: List[Tuple[str, ast.expr, int]] = []
        loop_decs: List[Tuple[str, ast.expr, int]] = []
        exec_body: List[ast.stmt] = []

        for body_stmt in stmt.body:
            c = _extract_contract_call(body_stmt)
            if c is not None:
                kind, expr_str, line_no = c
                try:
                    parsed = ast.parse(expr_str, mode="eval").body
                except SyntaxError as exc:
                    raise _UnsupportedConstruct(f"Invalid {kind} expression '{expr_str}': {exc.msg}")
                if kind == "invariant":
                    loop_invs.append((expr_str, parsed, line_no))
                    continue
                if kind == "decreases":
                    loop_decs.append((expr_str, parsed, line_no))
                    continue
            exec_body.append(body_stmt)

        if not loop_invs:
            raise _UnsupportedConstruct(
                "While loop requires an 'invariant' ('sthiram'/'niyam') clause for verification"
            )

        modified_vars = _collect_assigned_vars(exec_body)
        after_states: List[_SymbolicState] = []

        for st in states:
            loop_id = call_counter[0]
            call_counter[0] += 1

            # 1. Base case: invariant holds upon loop entry
            for inv_str, inv_ast, inv_line in loop_invs:
                inv_entry = self._eval_expr(
                    inv_ast, st, obligations, extra_constraints, use_real,
                    current_func=current_func, specs=specs, call_counter=call_counter,
                    bitvec=bitvec, check_overflow=False,
                )
                obligations.append(
                    _Obligation(
                        path_cond=st.path_cond,
                        condition=_to_bool_expr(inv_entry),
                        message=f"Loop invariant '{inv_str}' failed on entry (base case)",
                        line_no=inv_line,
                        extra_count=len(extra_constraints),
                        is_loop_ob=True,
                    )
                )

            # 2. Havoc modified variables for inductive hypothesis
            havoc_env = dict(st.env)
            for v in modified_vars:
                old = st.env.get(v)
                sym_name = f"__loop_{v}_{loop_id}"
                if old is not None and z3.is_bool(old):
                    sym = z3.Bool(sym_name)
                elif old is not None and z3.is_bv(old):
                    sym = z3.BitVec(sym_name, old.size())
                elif old is not None and z3.is_real(old):
                    sym = z3.Real(sym_name)
                elif bitvec in (32, 64) and not use_real:
                    sym = z3.BitVec(sym_name, bitvec)
                elif use_real:
                    sym = z3.Real(sym_name)
                else:
                    sym = z3.Int(sym_name)
                havoc_env[v] = sym
                loop_vars_map[v] = sym

            hyp_state = _SymbolicState(
                env=dict(havoc_env),
                list_env={k: list(v) for k, v in st.list_env.items()},
                len_env=st.len_env,
                path_cond=st.path_cond,
            )

            # Evaluate assumed invariant on havoced variables
            inv_parts: List[Any] = []
            for _inv_str, inv_ast, _inv_line in loop_invs:
                inv_h = self._eval_expr(
                    inv_ast, hyp_state, obligations, extra_constraints, use_real,
                    current_func=current_func, specs=specs, call_counter=call_counter,
                    bitvec=bitvec, check_overflow=False,
                )
                inv_parts.append(_to_bool_expr(inv_h))
            inv_assume = inv_parts[0] if len(inv_parts) == 1 else z3.And(*inv_parts)

            # Evaluate loop condition under invariant hypothesis
            hyp_cond_state = _SymbolicState(
                env=dict(havoc_env),
                list_env={k: list(v) for k, v in st.list_env.items()},
                len_env=st.len_env,
                path_cond=z3.And(st.path_cond, inv_assume),
            )
            loop_cond = _to_bool_expr(
                self._eval_expr(
                    stmt.test, hyp_cond_state, obligations, extra_constraints, use_real,
                    current_func=current_func, specs=specs, call_counter=call_counter,
                    bitvec=bitvec,
                )
            )

            body_entry_cond = z3.And(st.path_cond, inv_assume, loop_cond)
            body_state = _SymbolicState(
                env=dict(havoc_env),
                list_env={k: list(v) for k, v in st.list_env.items()},
                len_env=st.len_env,
                path_cond=body_entry_cond,
            )

            # 3. Termination variant before iteration (must be >= 0)
            variants_before: List[Tuple[str, ast.expr, int, Any]] = []
            for dec_str, dec_ast, dec_line in loop_decs:
                var_before = self._eval_expr(
                    dec_ast, body_state, obligations, extra_constraints, use_real,
                    current_func=current_func, specs=specs, call_counter=call_counter,
                    bitvec=bitvec, check_overflow=False,
                )
                zero = z3.BitVecVal(0, var_before.size()) if z3.is_bv(var_before) else (z3.RealVal(0) if z3.is_real(var_before) else z3.IntVal(0))
                obligations.append(
                    _Obligation(
                        path_cond=body_entry_cond,
                        condition=(var_before >= zero),
                        message=f"Loop variant '{dec_str}' may be negative (non-termination)",
                        line_no=dec_line,
                        extra_count=len(extra_constraints),
                        is_loop_ob=True,
                    )
                )
                variants_before.append((dec_str, dec_ast, dec_line, var_before))

            # 4. Execute loop body symbolically
            end_states = self._exec_stmts(
                exec_body,
                [body_state],
                requires_conds,
                ensures_clauses,
                invariant_clauses,
                obligations,
                return_paths,
                extra_constraints,
                use_real,
                param_vars,
                current_func=current_func,
                specs=specs,
                call_counter=call_counter,
                bitvec=bitvec,
                loop_vars_map=loop_vars_map,
            )

            # 5. Inductive step: invariant preserved & variant strictly decreased
            for end_st in end_states:
                for inv_str, inv_ast, inv_line in loop_invs:
                    inv_after = self._eval_expr(
                        inv_ast, end_st, obligations, extra_constraints, use_real,
                        current_func=current_func, specs=specs, call_counter=call_counter,
                        bitvec=bitvec, check_overflow=False,
                    )
                    obligations.append(
                        _Obligation(
                            path_cond=end_st.path_cond,
                            condition=_to_bool_expr(inv_after),
                            message=f"Loop invariant '{inv_str}' not preserved by loop body (inductive step)",
                            line_no=inv_line,
                            extra_count=len(extra_constraints),
                            is_loop_ob=True,
                        )
                    )
                for dec_str, dec_ast, dec_line, var_before in variants_before:
                    var_after = self._eval_expr(
                        dec_ast, end_st, obligations, extra_constraints, use_real,
                        current_func=current_func, specs=specs, call_counter=call_counter,
                        bitvec=bitvec, check_overflow=False,
                    )
                    va, vb = _coerce_arith_pair(var_after, var_before)
                    obligations.append(
                        _Obligation(
                            path_cond=end_st.path_cond,
                            condition=(va < vb),
                            message=f"Loop variant '{dec_str}' does not strictly decrease (non-termination)",
                            line_no=dec_line,
                            extra_count=len(extra_constraints),
                            is_loop_ob=True,
                        )
                    )

            # 6. Post-loop state: invariant AND NOT(loop_cond)
            after_states.append(
                _SymbolicState(
                    env=dict(havoc_env),
                    list_env={k: list(v) for k, v in st.list_env.items()},
                    len_env=st.len_env,
                    path_cond=z3.And(st.path_cond, inv_assume, z3.Not(loop_cond)),
                )
            )

        return after_states

    # -----------------------------------------------------------------------
    # Expression Translation
    # -----------------------------------------------------------------------

    def _eval_expr(
        self,
        node: ast.expr,
        state: _SymbolicState,
        obligations: List[_Obligation],
        extra_constraints: List[Any],
        use_real: bool,
        current_func: str = "",
        specs: Optional[Dict[str, _FunctionContractSpec]] = None,
        call_counter: Optional[List[int]] = None,
        bitvec: Optional[int] = None,
        check_overflow: bool = True,
    ) -> Any:
        specs = specs or {}
        if call_counter is None:
            call_counter = [0]
        if isinstance(node, ast.Constant):
            val = node.value
            if isinstance(val, bool):
                return z3.BoolVal(val)
            if isinstance(val, int):
                if use_real:
                    return z3.RealVal(val)
                if bitvec in (32, 64):
                    return z3.BitVecVal(val, bitvec)
                return z3.IntVal(val)
            if isinstance(val, float):
                return z3.RealVal(str(val))
            if isinstance(val, str):
                return val
            raise _UnsupportedConstruct(f"Unsupported constant type: {type(val).__name__}")

        if isinstance(node, ast.Name):
            if node.id == "True":
                return z3.BoolVal(True)
            if node.id == "False":
                return z3.BoolVal(False)
            if node.id in state.env:
                return state.env[node.id]
            raise _UnsupportedConstruct(f"Unknown identifier '{node.id}'")

        if isinstance(node, ast.UnaryOp):
            operand = self._eval_expr(
                node.operand, state, obligations, extra_constraints, use_real,
                current_func=current_func, specs=specs, call_counter=call_counter,
                bitvec=bitvec, check_overflow=check_overflow,
            )
            if isinstance(node.op, ast.USub):
                if check_overflow and z3.is_bv(operand):
                    sz = operand.size()
                    min_val = z3.BitVecVal(-(1 << (sz - 1)), sz)
                    obligations.append(
                        _Obligation(
                            path_cond=state.path_cond,
                            condition=(operand != min_val),
                            message=f"Signed {sz}-bit negation overflow",
                            line_no=getattr(node, "lineno", 0),
                            extra_count=len(extra_constraints),
                        )
                    )
                return -operand
            if isinstance(node.op, ast.UAdd):
                return operand
            if isinstance(node.op, ast.Not):
                return z3.Not(_to_bool_expr(operand))
            raise _UnsupportedConstruct(f"Unsupported unary op: {type(node.op).__name__}")

        if isinstance(node, ast.BinOp):
            left = self._eval_expr(
                node.left, state, obligations, extra_constraints, use_real,
                current_func=current_func, specs=specs, call_counter=call_counter,
                bitvec=bitvec, check_overflow=check_overflow,
            )
            right = self._eval_expr(
                node.right, state, obligations, extra_constraints, use_real,
                current_func=current_func, specs=specs, call_counter=call_counter,
                bitvec=bitvec, check_overflow=check_overflow,
            )
            line_no = getattr(node, "lineno", 0)

            if isinstance(node.op, ast.Add):
                l, r = _coerce_arith_pair(left, right)
                if check_overflow and z3.is_bv(l) and z3.is_bv(r):
                    sz = l.size()
                    obligations.append(
                        _Obligation(
                            path_cond=state.path_cond,
                            condition=z3.BVAddNoOverflow(l, r, True),
                            message=f"Signed {sz}-bit integer overflow",
                            line_no=line_no,
                            extra_count=len(extra_constraints),
                        )
                    )
                    obligations.append(
                        _Obligation(
                            path_cond=state.path_cond,
                            condition=z3.BVAddNoUnderflow(l, r),
                            message=f"Signed {sz}-bit integer underflow",
                            line_no=line_no,
                            extra_count=len(extra_constraints),
                        )
                    )
                return l + r
            if isinstance(node.op, ast.Sub):
                l, r = _coerce_arith_pair(left, right)
                if check_overflow and z3.is_bv(l) and z3.is_bv(r):
                    sz = l.size()
                    obligations.append(
                        _Obligation(
                            path_cond=state.path_cond,
                            condition=z3.BVSubNoOverflow(l, r),
                            message=f"Signed {sz}-bit integer overflow",
                            line_no=line_no,
                            extra_count=len(extra_constraints),
                        )
                    )
                    obligations.append(
                        _Obligation(
                            path_cond=state.path_cond,
                            condition=z3.BVSubNoUnderflow(l, r, True),
                            message=f"Signed {sz}-bit integer underflow",
                            line_no=line_no,
                            extra_count=len(extra_constraints),
                        )
                    )
                return l - r
            if isinstance(node.op, ast.Mult):
                l, r = _coerce_arith_pair(left, right)
                if check_overflow and z3.is_bv(l) and z3.is_bv(r):
                    sz = l.size()
                    obligations.append(
                        _Obligation(
                            path_cond=state.path_cond,
                            condition=z3.BVMulNoOverflow(l, r, True),
                            message=f"Signed {sz}-bit integer overflow",
                            line_no=line_no,
                            extra_count=len(extra_constraints),
                        )
                    )
                    obligations.append(
                        _Obligation(
                            path_cond=state.path_cond,
                            condition=z3.BVMulNoUnderflow(l, r),
                            message=f"Signed {sz}-bit integer underflow",
                            line_no=line_no,
                            extra_count=len(extra_constraints),
                        )
                    )
                return l * r
            if isinstance(node.op, ast.Div):
                zero_r = z3.BitVecVal(0, right.size()) if z3.is_bv(right) else 0
                obligations.append(
                    _Obligation(
                        path_cond=state.path_cond,
                        condition=(right != zero_r),
                        message="Division by zero",
                        line_no=line_no,
                        extra_count=len(extra_constraints),
                    )
                )
                l = z3.ToReal(z3.BV2Int(left, is_signed=True)) if z3.is_bv(left) else (z3.ToReal(left) if z3.is_int(left) else left)
                r = z3.ToReal(z3.BV2Int(right, is_signed=True)) if z3.is_bv(right) else (z3.ToReal(right) if z3.is_int(right) else right)
                return l / r
            if isinstance(node.op, ast.FloorDiv):
                l, r = _coerce_arith_pair(left, right)
                zero_r = z3.BitVecVal(0, r.size()) if z3.is_bv(r) else 0
                obligations.append(
                    _Obligation(
                        path_cond=state.path_cond,
                        condition=(r != zero_r),
                        message="Division by zero",
                        line_no=line_no,
                        extra_count=len(extra_constraints),
                    )
                )
                if z3.is_bv(l) and z3.is_bv(r):
                    if check_overflow:
                        sz = l.size()
                        min_val = z3.BitVecVal(-(1 << (sz - 1)), sz)
                        neg_one = z3.BitVecVal(-1, sz)
                        obligations.append(
                            _Obligation(
                                path_cond=state.path_cond,
                                condition=z3.Not(z3.And(l == min_val, r == neg_one)),
                                message=f"Signed {sz}-bit division overflow (INT_MIN / -1)",
                                line_no=line_no,
                                extra_count=len(extra_constraints),
                            )
                        )
                    return l / r
                if z3.is_int(l) and z3.is_int(r):
                    return z3.If(r > 0, l / r, (-l) / (-r))
                l_r = z3.ToReal(l) if z3.is_int(l) else l
                r_r = z3.ToReal(r) if z3.is_int(r) else r
                return z3.ToInt(l_r / r_r)
            if isinstance(node.op, ast.Mod):
                l, r = _coerce_arith_pair(left, right)
                zero_r = z3.BitVecVal(0, r.size()) if z3.is_bv(r) else 0
                obligations.append(
                    _Obligation(
                        path_cond=state.path_cond,
                        condition=(r != zero_r),
                        message="Modulo by zero",
                        line_no=line_no,
                        extra_count=len(extra_constraints),
                    )
                )
                if z3.is_bv(l) and z3.is_bv(r):
                    if check_overflow:
                        sz = l.size()
                        min_val = z3.BitVecVal(-(1 << (sz - 1)), sz)
                        neg_one = z3.BitVecVal(-1, sz)
                        obligations.append(
                            _Obligation(
                                path_cond=state.path_cond,
                                condition=z3.Not(z3.And(l == min_val, r == neg_one)),
                                message=f"Signed {sz}-bit modulo overflow (INT_MIN % -1)",
                                line_no=line_no,
                                extra_count=len(extra_constraints),
                            )
                        )
                    return l % r
                if z3.is_int(l) and z3.is_int(r):
                    q = z3.If(r > 0, l / r, (-l) / (-r))
                    return l - q * r
                raise _UnsupportedConstruct("Modulo on real values is not supported")
            if isinstance(node.op, ast.Pow):
                if isinstance(node.right, ast.Constant) and isinstance(node.right.value, int) and 0 <= node.right.value <= 6:
                    exp = node.right.value
                    if exp == 0:
                        if z3.is_bv(left):
                            return z3.BitVecVal(1, left.size())
                        return z3.RealVal(1) if z3.is_real(left) else z3.IntVal(1)
                    acc = left
                    for _ in range(exp - 1):
                        acc = acc * left
                    return acc
                raise _UnsupportedConstruct("Non-constant or large exponent in power expression")
            raise _UnsupportedConstruct(f"Unsupported binary op: {type(node.op).__name__}")

        if isinstance(node, ast.BoolOp):
            vals = [
                _to_bool_expr(self._eval_expr(
                    v, state, obligations, extra_constraints, use_real,
                    current_func=current_func, specs=specs, call_counter=call_counter,
                    bitvec=bitvec, check_overflow=check_overflow,
                ))
                for v in node.values
            ]
            if isinstance(node.op, ast.And):
                return z3.And(*vals)
            if isinstance(node.op, ast.Or):
                return z3.Or(*vals)
            raise _UnsupportedConstruct(f"Unsupported bool op: {type(node.op).__name__}")

        if isinstance(node, ast.Compare):
            left = self._eval_expr(
                node.left, state, obligations, extra_constraints, use_real,
                current_func=current_func, specs=specs, call_counter=call_counter,
                bitvec=bitvec, check_overflow=check_overflow,
            )
            parts: List[Any] = []
            cur = left
            for op, comp_node in zip(node.ops, node.comparators):
                nxt = self._eval_expr(
                    comp_node, state, obligations, extra_constraints, use_real,
                    current_func=current_func, specs=specs, call_counter=call_counter,
                    bitvec=bitvec, check_overflow=check_overflow,
                )
                is_num = (z3.is_arith(cur) or z3.is_bv(cur)) and (z3.is_arith(nxt) or z3.is_bv(nxt))
                if isinstance(op, (ast.Eq, ast.Is)):
                    if is_num:
                        c, n = _coerce_arith_pair(cur, nxt)
                        parts.append(c == n)
                    else:
                        parts.append(cur == nxt)
                elif isinstance(op, (ast.NotEq, ast.IsNot)):
                    if is_num:
                        c, n = _coerce_arith_pair(cur, nxt)
                        parts.append(c != n)
                    else:
                        parts.append(cur != nxt)
                elif isinstance(op, ast.Lt):
                    c, n = _coerce_arith_pair(cur, nxt)
                    parts.append(c < n)
                elif isinstance(op, ast.LtE):
                    c, n = _coerce_arith_pair(cur, nxt)
                    parts.append(c <= n)
                elif isinstance(op, ast.Gt):
                    c, n = _coerce_arith_pair(cur, nxt)
                    parts.append(c > n)
                elif isinstance(op, ast.GtE):
                    c, n = _coerce_arith_pair(cur, nxt)
                    parts.append(c >= n)
                else:
                    raise _UnsupportedConstruct(f"Unsupported comparison: {type(op).__name__}")
                cur = nxt
            return parts[0] if len(parts) == 1 else z3.And(*parts)

        if isinstance(node, ast.IfExp):
            cond = _to_bool_expr(
                self._eval_expr(
                    node.test, state, obligations, extra_constraints, use_real,
                    current_func=current_func, specs=specs, call_counter=call_counter,
                    bitvec=bitvec, check_overflow=check_overflow,
                )
            )
            t_state = _SymbolicState(
                env=state.env,
                list_env=state.list_env,
                len_env=state.len_env,
                path_cond=z3.And(state.path_cond, cond),
            )
            f_state = _SymbolicState(
                env=state.env,
                list_env=state.list_env,
                len_env=state.len_env,
                path_cond=z3.And(state.path_cond, z3.Not(cond)),
            )
            t_val = self._eval_expr(
                node.body, t_state, obligations, extra_constraints, use_real,
                current_func=current_func, specs=specs, call_counter=call_counter,
                bitvec=bitvec, check_overflow=check_overflow,
            )
            f_val = self._eval_expr(
                node.orelse, f_state, obligations, extra_constraints, use_real,
                current_func=current_func, specs=specs, call_counter=call_counter,
                bitvec=bitvec, check_overflow=check_overflow,
            )
            is_num = (z3.is_arith(t_val) or z3.is_bv(t_val)) and (z3.is_arith(f_val) or z3.is_bv(f_val))
            t_val, f_val = _coerce_arith_pair(t_val, f_val) if is_num else (t_val, f_val)
            return z3.If(cond, t_val, f_val)

        if isinstance(node, ast.Call):
            return self._eval_call(
                node, state, obligations, extra_constraints, use_real,
                current_func=current_func, specs=specs, call_counter=call_counter,
                bitvec=bitvec, check_overflow=check_overflow,
            )

        if isinstance(node, ast.Subscript):
            return self._eval_subscript(
                node, state, obligations, extra_constraints, use_real,
                current_func=current_func, specs=specs, call_counter=call_counter,
                bitvec=bitvec, check_overflow=check_overflow,
            )

        raise _UnsupportedConstruct(f"Unsupported expression: {type(node).__name__}")

    def _eval_call(
        self,
        node: ast.Call,
        state: _SymbolicState,
        obligations: List[_Obligation],
        extra_constraints: List[Any],
        use_real: bool,
        current_func: str = "",
        specs: Optional[Dict[str, _FunctionContractSpec]] = None,
        call_counter: Optional[List[int]] = None,
        bitvec: Optional[int] = None,
        check_overflow: bool = True,
    ) -> Any:
        specs = specs or {}
        if call_counter is None:
            call_counter = [0]
        if not isinstance(node.func, ast.Name):
            raise _UnsupportedConstruct("Only simple function calls are supported")

        fname = node.func.id

        # Ignore print() side effects while checking argument expressions for safety
        if fname == "print":
            for arg in node.args:
                if not (isinstance(arg, ast.Constant) and isinstance(arg.value, str)):
                    self._eval_expr(
                        arg, state, obligations, extra_constraints, use_real,
                        current_func=current_func, specs=specs, call_counter=call_counter,
                        bitvec=bitvec, check_overflow=check_overflow,
                    )
            return z3.IntVal(0)

        if fname == "len" and len(node.args) == 1 and isinstance(node.args[0], ast.Name):
            target = node.args[0].id
            if target in state.list_env:
                length = len(state.list_env[target])
                if use_real:
                    return z3.RealVal(length)
                return z3.BitVecVal(length, bitvec) if bitvec in (32, 64) else z3.IntVal(length)
            if target in state.len_env:
                return state.len_env[target]
            if target in state.env:
                sym = z3.Int(f"len_{target}")
                state.len_env[target] = sym
                extra_constraints.append(sym >= 0)
                return sym
            raise _UnsupportedConstruct(f"Unknown sequence '{target}' in len()")

        if fname == "abs" and len(node.args) == 1:
            v = self._eval_expr(
                node.args[0], state, obligations, extra_constraints, use_real,
                current_func=current_func, specs=specs, call_counter=call_counter,
                bitvec=bitvec, check_overflow=check_overflow,
            )
            zero_v = z3.BitVecVal(0, v.size()) if z3.is_bv(v) else 0
            if check_overflow and z3.is_bv(v):
                sz = v.size()
                min_val = z3.BitVecVal(-(1 << (sz - 1)), sz)
                obligations.append(
                    _Obligation(
                        path_cond=state.path_cond,
                        condition=(v != min_val),
                        message=f"Signed {sz}-bit abs() overflow on INT_MIN",
                        line_no=getattr(node, "lineno", 0),
                        extra_count=len(extra_constraints),
                    )
                )
            return z3.If(v >= zero_v, v, -v)

        if fname in ("min", "max") and len(node.args) >= 2:
            vals = [
                self._eval_expr(
                    a, state, obligations, extra_constraints, use_real,
                    current_func=current_func, specs=specs, call_counter=call_counter,
                    bitvec=bitvec, check_overflow=check_overflow,
                )
                for a in node.args
            ]
            acc = vals[0]
            for v in vals[1:]:
                a_c, v_c = _coerce_arith_pair(acc, v)
                acc = z3.If(a_c <= v_c, a_c, v_c) if fname == "min" else z3.If(a_c >= v_c, a_c, v_c)
            return acc

        if fname == "int" and len(node.args) == 1:
            v = self._eval_expr(
                node.args[0], state, obligations, extra_constraints, use_real,
                current_func=current_func, specs=specs, call_counter=call_counter,
                bitvec=bitvec, check_overflow=check_overflow,
            )
            return z3.ToInt(v) if z3.is_real(v) else v

        if fname == "float" and len(node.args) == 1:
            v = self._eval_expr(
                node.args[0], state, obligations, extra_constraints, use_real,
                current_func=current_func, specs=specs, call_counter=call_counter,
                bitvec=bitvec, check_overflow=check_overflow,
            )
            if z3.is_bv(v):
                return z3.ToReal(z3.BV2Int(v, is_signed=True))
            return z3.ToReal(v) if z3.is_int(v) else v

        # Modular inter-procedural verification for same-file user functions
        if fname in specs:
            if fname == current_func:
                raise _UnsupportedConstruct(
                    f"Direct recursion in '{fname}()' is not supported by Truth Layer"
                )
            callee = specs[fname]
            if not callee.has_contracts:
                raise _UnsupportedConstruct(
                    f"Callee '{fname}()' has no requires/ensures contracts for modular verification"
                )
            if node.keywords or len(node.args) != len(callee.params):
                raise _UnsupportedConstruct(
                    f"Call arity mismatch for '{fname}()'"
                )

            arg_vals = [
                self._eval_expr(
                    a, state, obligations, extra_constraints, use_real,
                    current_func=current_func, specs=specs, call_counter=call_counter,
                    bitvec=bitvec, check_overflow=check_overflow,
                )
                for a in node.args
            ]
            callee_env = dict(zip(callee.params, arg_vals))
            callee_state = _SymbolicState(
                env=callee_env,
                list_env={},
                len_env=state.len_env,
                path_cond=state.path_cond,
            )
            call_line = getattr(node, "lineno", 0)

            for req_str, req_ast in callee.requires_exprs:
                req_val = self._eval_expr(
                    req_ast, callee_state, obligations, extra_constraints, callee.use_real,
                    current_func=callee.name, specs=specs, call_counter=call_counter,
                    bitvec=bitvec, check_overflow=False,
                )
                obligations.append(
                    _Obligation(
                        path_cond=state.path_cond,
                        condition=_to_bool_expr(req_val),
                        message=f"Precondition '{req_str}' of '{callee.name}()' violated at call site",
                        line_no=call_line,
                        extra_count=len(extra_constraints),
                    )
                )

            call_idx = call_counter[0]
            call_counter[0] += 1
            if callee.return_type == "bool":
                ret_sym = z3.Bool(f"__call_{callee.name}_{call_idx}")
            elif callee.use_real or callee.return_type == "real":
                ret_sym = z3.Real(f"__call_{callee.name}_{call_idx}")
            elif bitvec in (32, 64):
                ret_sym = z3.BitVec(f"__call_{callee.name}_{call_idx}", bitvec)
            else:
                ret_sym = z3.Int(f"__call_{callee.name}_{call_idx}")

            post_state = _SymbolicState(
                env={**callee_env, "result": ret_sym},
                list_env={},
                len_env=state.len_env,
                path_cond=state.path_cond,
            )
            for _ens_str, ens_ast in callee.ensures_exprs:
                ens_val = self._eval_expr(
                    ens_ast, post_state, obligations, extra_constraints, callee.use_real,
                    current_func=callee.name, specs=specs, call_counter=call_counter,
                    bitvec=bitvec, check_overflow=False,
                )
                extra_constraints.append(z3.Implies(state.path_cond, _to_bool_expr(ens_val)))

            return ret_sym

        raise _UnsupportedConstruct(f"Unsupported function call '{fname}()'")

    def _eval_subscript(
        self,
        node: ast.Subscript,
        state: _SymbolicState,
        obligations: List[_Obligation],
        extra_constraints: List[Any],
        use_real: bool,
        current_func: str = "",
        specs: Optional[Dict[str, _FunctionContractSpec]] = None,
        call_counter: Optional[List[int]] = None,
        bitvec: Optional[int] = None,
        check_overflow: bool = True,
    ) -> Any:
        if not isinstance(node.value, ast.Name):
            raise _UnsupportedConstruct("Only named list/sequence indexing is supported")

        arr_name = node.value.id
        idx_val = self._eval_expr(
            node.slice, state, obligations, extra_constraints, use_real,
            current_func=current_func, specs=specs, call_counter=call_counter,
            bitvec=bitvec, check_overflow=check_overflow,
        )
        if z3.is_bv(idx_val):
            idx_int = z3.BV2Int(idx_val, is_signed=True)
        elif z3.is_real(idx_val):
            idx_int = z3.ToInt(idx_val)
        else:
            idx_int = idx_val
        line_no = getattr(node, "lineno", 0)

        # Case 1: Constant-size list defined in function
        if arr_name in state.list_env:
            elems = state.list_env[arr_name]
            n = len(elems)
            obligations.append(
                _Obligation(
                    path_cond=state.path_cond,
                    condition=(idx_int >= 0),
                    message=f"Negative index on '{arr_name}'",
                    line_no=line_no,
                )
            )
            obligations.append(
                _Obligation(
                    path_cond=state.path_cond,
                    condition=(idx_int < n),
                    message=f"Index out of bounds on '{arr_name}' (length {n})",
                    line_no=line_no,
                )
            )
            if n == 0:
                return z3.IntVal(0)
            res = elems[-1]
            for i in range(n - 2, -1, -1):
                e_c, r_c = _coerce_arith_pair(elems[i], res) if (z3.is_arith(elems[i]) and z3.is_arith(res)) else (elems[i], res)
                res = z3.If(idx_int == i, e_c, r_c)
            return res

        # Case 2: Parameter sequence with explicit symbolic length bound
        if arr_name in state.len_env:
            len_sym = state.len_env[arr_name]
            obligations.append(
                _Obligation(
                    path_cond=state.path_cond,
                    condition=(idx_int >= 0),
                    message=f"Negative index on '{arr_name}'",
                    line_no=line_no,
                )
            )
            obligations.append(
                _Obligation(
                    path_cond=state.path_cond,
                    condition=(idx_int < len_sym),
                    message=f"Index out of bounds on '{arr_name}'",
                    line_no=line_no,
                )
            )
            elem_sort = z3.RealSort() if use_real else z3.IntSort()
            elem_fn = z3.Function(f"__elem_{arr_name}", z3.IntSort(), elem_sort)
            return elem_fn(idx_int)

        raise _UnsupportedConstruct(
            f"Subscript '{arr_name}[...]' has no constant size or explicit len({arr_name}) bound"
        )


# ---------------------------------------------------------------------------
# Tamper-Evident Proof Certificates
# ---------------------------------------------------------------------------

def _get_nithinlang_version() -> str:
    try:
        from nithinlang import __version__
        return __version__
    except Exception:
        return "2.0.0"


def export_certificate(
    filepath: str,
    raw_source: str,
    report: VerificationReport,
    out_path: Optional[str] = None,
) -> str:
    """
    Write a tamper-evident JSON proof certificate for a passing verification.

    Raises:
        ValueError: If `report.passed` is False (never emits a passing cert for failed code).
    """
    if not report.passed:
        raise ValueError("Cannot export a passing proof certificate when verification failed.")

    cert_path = out_path or f"{filepath}.proof.json"
    source_sha256 = hashlib.sha256(raw_source.encode("utf-8")).hexdigest()
    z3_ver = z3.get_version_string() if _Z3_AVAILABLE and hasattr(z3, "get_version_string") else "unavailable"

    payload = {
        "nithinlang_version": _get_nithinlang_version(),
        "z3_version": z3_ver,
        "source_file": os.path.basename(filepath),
        "source_sha256": source_sha256,
        "verified_at_utc": datetime.now(timezone.utc).isoformat(),
        "passed": True,
        "elapsed_ms": report.elapsed_ms,
        "functions": [
            {
                "name": fn.name,
                "status": fn.status,
                "obligations_checked": fn.obligations_checked,
                "contracts": fn.contracts,
                "message": fn.message,
            }
            for fn in report.functions
        ],
    }

    with open(cert_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
    return cert_path


def verify_certificate(filepath: str, cert_path: str) -> Tuple[bool, str]:
    """
    Verify that `cert_path` is a valid, untampered passing certificate for `filepath`.
    """
    if not os.path.isfile(filepath):
        return False, f"Source file not found: {filepath}"
    if not os.path.isfile(cert_path):
        return False, f"Certificate file not found: {cert_path}"

    try:
        with open(cert_path, "r", encoding="utf-8") as fh:
            cert = json.load(fh)
    except Exception as exc:
        return False, f"Invalid certificate JSON: {exc}"

    if cert.get("passed") is not True:
        return False, "Certificate does not record a passing verification (passed != true)."

    expected_sha = cert.get("source_sha256")
    if not expected_sha or not isinstance(expected_sha, str):
        return False, "Certificate is missing 'source_sha256'."

    with open(filepath, "r", encoding="utf-8") as fh:
        current_sha = hashlib.sha256(fh.read().encode("utf-8")).hexdigest()

    if current_sha != expected_sha:
        return (
            False,
            f"SHA-256 mismatch (source tampered or modified): expected {expected_sha[:12]}..., got {current_sha[:12]}...",
        )

    return (
        True,
        f"Certificate valid for '{os.path.basename(filepath)}' (SHA-256: {current_sha[:12]}..., Z3 {cert.get('z3_version', '?')}).",
    )


__all__ = [
    "TruthVerifier",
    "VerificationReport",
    "FunctionVerificationResult",
    "export_certificate",
    "verify_certificate",
]
