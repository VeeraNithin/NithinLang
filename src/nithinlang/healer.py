# src/nithinlang/healer.py
"""
NithinLang Closed-Loop Self-Healing Verifier (`nithin heal`)
============================================================
Automatically diagnoses Z3 counterexamples and synthesizes minimal contract
preconditions (`--strategy contract`) or defensive runtime guards (`--strategy code`)
until every function passes formal verification (`✓ PROVED`).
"""

from __future__ import annotations

import ast
import difflib
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

from nithinlang.parser import NithinParser
from nithinlang.verifier import (
    FunctionVerificationResult,
    TruthVerifier,
    VerificationReport,
    _extract_contract_call,
)


@dataclass
class HealResult:
    """Outcome of a closed-loop self-healing session."""
    healed          : bool
    iterations      : int
    original_source : str
    healed_source   : str
    changes         : List[str] = field(default_factory=list)
    report          : Optional[VerificationReport] = None
    diff            : str = ""


_LANG_TOKENS: Dict[str, Dict[str, str]] = {
    "english": {
        "requires": "requires",
        "ensures": "ensures",
        "if": "if",
        "else": "else",
        "return": "return",
        "and": "and",
        "or": "or",
        "not": "not",
        "def": "def",
    },
    "telugu": {
        "requires": "avasaram",
        "ensures": "haami",
        "if": "ayithe",
        "else": "lekapothe",
        "return": "tiskonu",
        "and": "mariyu_kuda",
        "or": "leda",
        "not": "kadu",
        "def": "cheyyandi",
    },
    "hindi": {
        "requires": "shart",
        "ensures": "vaada",
        "if": "agar",
        "else": "warna",
        "return": "wapas",
        "and": "aur",
        "or": "ya",
        "not": "nahi",
        "def": "kaam",
    },
}


def _translate_expr_to_lang(expr: str, language: str) -> str:
    """Translate Python boolean operators in a synthesized guard to target language."""
    tokens = _LANG_TOKENS.get(language, _LANG_TOKENS["english"])
    out = expr
    if language != "english":
        out = re.sub(r"\band\b", tokens["and"], out)
        out = re.sub(r"\bor\b", tokens["or"], out)
        out = re.sub(r"\bnot\b", tokens["not"], out)
    return out


def _find_raw_func_header(raw_lines: List[str], func_name: str) -> Optional[int]:
    """Return 0-based index of the function definition header in raw .nl lines."""
    pat = re.compile(rf"^\s*(?:def|cheyyandi|kaam)\s+{re.escape(func_name)}\s*\(")
    for idx, line in enumerate(raw_lines):
        if pat.match(line):
            return idx
    return None


def _get_func_body_indent(raw_lines: List[str], header_idx: int) -> str:
    """Detect indentation used inside a function body."""
    header_indent = raw_lines[header_idx][: len(raw_lines[header_idx]) - len(raw_lines[header_idx].lstrip())]
    for line in raw_lines[header_idx + 1 :]:
        if not line.strip():
            continue
        indent = line[: len(line) - len(line.lstrip())]
        if len(indent) > len(header_indent):
            return indent
        break
    return header_indent + "    "


def _insert_requires_in_raw(
    raw_source: str,
    func_name: str,
    language: str,
    condition_py: str,
) -> Optional[str]:
    """Insert a `requires` / `avasaram` / `shart` line right after the function header."""
    raw_lines = raw_source.splitlines()
    header_idx = _find_raw_func_header(raw_lines, func_name)
    if header_idx is None:
        return None

    req_kw = _LANG_TOKENS.get(language, _LANG_TOKENS["english"])["requires"]
    cond_native = _translate_expr_to_lang(condition_py, language)
    body_indent = _get_func_body_indent(raw_lines, header_idx)
    new_line = f"{body_indent}{req_kw} {cond_native}"

    # Avoid inserting an identical line twice
    for line in raw_lines[header_idx + 1 : header_idx + 10]:
        if line.strip() == new_line.strip():
            return None

    raw_lines.insert(header_idx + 1, new_line)
    trailing = "\n" if raw_source.endswith("\n") else ""
    return "\n".join(raw_lines) + trailing


def _extract_divisors_at_line(func_def: ast.FunctionDef, target_line: int) -> List[str]:
    """Find divisor expressions in /, //, % nodes near target_line."""
    divisors: List[str] = []
    for node in ast.walk(func_def):
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Div, ast.FloorDiv, ast.Mod)):
            if getattr(node, "lineno", 0) == target_line or not divisors:
                try:
                    divisors.append(ast.unparse(node.right))
                except Exception:
                    pass
    return divisors


def _find_return_expr_at_line(func_def: ast.FunctionDef, target_line: int) -> Optional[ast.expr]:
    for node in ast.walk(func_def):
        if isinstance(node, ast.Return) and getattr(node, "lineno", 0) == target_line and node.value is not None:
            return node.value
    for node in ast.walk(func_def):
        if isinstance(node, ast.Return) and node.value is not None:
            return node.value
    return None


def _simplify_guard_from_ensures(ensures_expr_str: str, ret_expr: ast.expr) -> str:
    """Substitute `result` with `ret_expr` in an ensures clause, simplifying simple `a - b >= 0`."""
    try:
        ens_ast = ast.parse(ensures_expr_str, mode="eval").body
    except SyntaxError:
        return ensures_expr_str

    # Special-case simplification: `result >= 0` with `a - b` -> `a >= b`
    if (
        isinstance(ens_ast, ast.Compare)
        and len(ens_ast.ops) == 1
        and isinstance(ens_ast.ops[0], ast.GtE)
        and isinstance(ens_ast.left, ast.Name)
        and ens_ast.left.id == "result"
        and isinstance(ens_ast.comparators[0], ast.Constant)
        and ens_ast.comparators[0].value == 0
        and isinstance(ret_expr, ast.BinOp)
        and isinstance(ret_expr.op, ast.Sub)
    ):
        return f"{ast.unparse(ret_expr.left)} >= {ast.unparse(ret_expr.right)}"

    class _SubResult(ast.NodeTransformer):
        def visit_Name(self, node: ast.Name) -> ast.AST:
            if node.id == "result":
                return ret_expr
            return node

    replaced = _SubResult().visit(ens_ast)
    ast.fix_missing_locations(replaced)
    return ast.unparse(replaced)


def _insert_guard_before_line(
    raw_source: str,
    func_name: str,
    func_ast: ast.FunctionDef,
    target_ast_line: int,
    language: str,
    guard_cond_py: str,
    fallback_ret: str = "0",
) -> Optional[str]:
    """Insert `if <guard_cond>: return <fallback>` right before target_ast_line."""
    raw_lines = raw_source.splitlines()
    header_idx = _find_raw_func_header(raw_lines, func_name)
    if header_idx is None:
        return None

    rel_offset = max(1, target_ast_line - func_ast.lineno)
    target_raw_idx = header_idx + rel_offset
    if target_raw_idx >= len(raw_lines):
        return None

    line = raw_lines[target_raw_idx]
    indent = line[: len(line) - len(line.lstrip())]
    tokens = _LANG_TOKENS.get(language, _LANG_TOKENS["english"])
    cond_native = _translate_expr_to_lang(guard_cond_py, language)
    guard_lines = [
        f"{indent}{tokens['if']} {cond_native}:",
        f"{indent}    {tokens['return']} {fallback_ret}",
    ]
    raw_lines[target_raw_idx:target_raw_idx] = guard_lines
    trailing = "\n" if raw_source.endswith("\n") else ""
    return "\n".join(raw_lines) + trailing


def _rewrite_return_clamp(
    raw_source: str,
    func_name: str,
    func_ast: ast.FunctionDef,
    target_ast_line: int,
    language: str,
    ensures_expr_str: str,
) -> Optional[str]:
    """For `code` strategy on `result >= L` / `result <= U`, clamp return expression."""
    raw_lines = raw_source.splitlines()
    header_idx = _find_raw_func_header(raw_lines, func_name)
    if header_idx is None:
        return None

    rel_offset = max(1, target_ast_line - func_ast.lineno)
    target_raw_idx = header_idx + rel_offset
    if target_raw_idx >= len(raw_lines):
        return None

    line = raw_lines[target_raw_idx]
    stripped = line.strip()
    tokens = _LANG_TOKENS.get(language, _LANG_TOKENS["english"])
    ret_kw = tokens["return"]
    if not stripped.startswith(f"{ret_kw} "):
        return None

    ret_expr_raw = stripped[len(ret_kw) :].strip()
    indent = line[: len(line) - len(line.lstrip())]

    m_ge = re.match(r"^result\s*>=\s*(-?\d+)$", ensures_expr_str.strip())
    if m_ge:
        bound = m_ge.group(1)
        new_block = [
            f"{indent}{tokens['if']} ({ret_expr_raw}) < {bound}:",
            f"{indent}    {ret_kw} {bound}",
            line,
        ]
        raw_lines[target_raw_idx : target_raw_idx + 1] = new_block
        trailing = "\n" if raw_source.endswith("\n") else ""
        return "\n".join(raw_lines) + trailing

    m_le = re.match(r"^result\s*<=\s*(-?\d+)$", ensures_expr_str.strip())
    if m_le:
        bound = m_le.group(1)
        new_block = [
            f"{indent}{tokens['if']} ({ret_expr_raw}) > {bound}:",
            f"{indent}    {ret_kw} {bound}",
            line,
        ]
        raw_lines[target_raw_idx : target_raw_idx + 1] = new_block
        trailing = "\n" if raw_source.endswith("\n") else ""
        return "\n".join(raw_lines) + trailing

    return None


class TruthHealer:
    """
    Closed-loop self-healing compiler powered by TruthVerifier (Z3).
    Iteratively repairs failed contracts/code and ONLY accepts a repair
    when NithinParser + TruthVerifier both pass.
    """

    def __init__(self, bitvec: Optional[int] = None) -> None:
        self._bitvec = bitvec
        self._parser = NithinParser()
        self._verifier = TruthVerifier()

    def heal(
        self,
        raw_source: str,
        max_iters: int = 4,
        strategy: str = "contract",
        use_llm: bool = False,
        filepath: str = "<source>",
    ) -> HealResult:
        """
        Attempt to heal all verification failures in `raw_source`.

        Args:
            raw_source : Full NithinLang `.nl` source string.
            max_iters  : Maximum repair iterations.
            strategy   : `"contract"` (synthesize `requires`) or `"code"` (synthesize runtime guards).
            use_llm    : If True, try local AIEngine when deterministic repair cannot resolve.
        """
        current = raw_source
        changes: List[str] = []

        parsed = self._parser.parse(current, filename=filepath)
        if not parsed.success:
            return HealResult(
                healed=False,
                iterations=0,
                original_source=raw_source,
                healed_source=current,
                changes=["Parse failed before healing."],
                report=VerificationReport(passed=False, elapsed_ms=0.0, errors=[str(e) for e in parsed.errors]),
            )

        report = self._verifier.verify(parsed.translated_src, bitvec=self._bitvec)
        if report.passed and not report.errors:
            return HealResult(
                healed=True,
                iterations=0,
                original_source=raw_source,
                healed_source=current,
                changes=[],
                report=report,
                diff="",
            )

        for it in range(1, max_iters + 1):
            candidate = self._deterministic_step(
                current_raw=current,
                translated_src=parsed.translated_src,
                language=parsed.language,
                report=report,
                strategy=strategy,
                changes=changes,
            )

            if candidate is None and use_llm:
                candidate = self._llm_step(
                    current_raw=current,
                    language=parsed.language,
                    report=report,
                    changes=changes,
                )

            if candidate is None or candidate == current:
                break

            cand_parsed = self._parser.parse(candidate, filename=filepath)
            if not cand_parsed.success:
                break

            cand_report = self._verifier.verify(cand_parsed.translated_src, bitvec=self._bitvec)
            has_vacuous = any(
                "vacuous" in fn.message.lower() or "contradictory" in fn.message.lower()
                for fn in cand_report.functions
            )
            if has_vacuous:
                # Reject contradictory `requires` and retry with defensive code guard if using contract strategy
                if strategy == "contract":
                    code_changes: List[str] = []
                    code_cand = self._deterministic_step(
                        current_raw=current,
                        translated_src=parsed.translated_src,
                        language=parsed.language,
                        report=report,
                        strategy="code",
                        changes=code_changes,
                    )
                    if code_cand is not None:
                        code_parsed = self._parser.parse(code_cand, filename=filepath)
                        if code_parsed.success:
                            code_rep = self._verifier.verify(code_parsed.translated_src, bitvec=self._bitvec)
                            code_vacuous = any(
                                "vacuous" in fn.message.lower() or "contradictory" in fn.message.lower()
                                for fn in code_rep.functions
                            )
                            if not code_vacuous:
                                changes.extend(code_changes)
                                current = code_cand
                                parsed = code_parsed
                                report = code_rep
                                if report.passed and not report.errors:
                                    diff_txt = "\n".join(
                                        difflib.unified_diff(
                                            raw_source.splitlines(),
                                            current.splitlines(),
                                            fromfile=f"{filepath} (original)",
                                            tofile=f"{filepath} (healed)",
                                            lineterm="",
                                        )
                                    )
                                    return HealResult(
                                        healed=True,
                                        iterations=it,
                                        original_source=raw_source,
                                        healed_source=current,
                                        changes=changes,
                                        report=report,
                                        diff=diff_txt,
                                    )
                                continue
                break

            current = candidate
            parsed = cand_parsed
            report = cand_report

            if report.passed and not report.errors:
                diff_txt = "\n".join(
                    difflib.unified_diff(
                        raw_source.splitlines(),
                        current.splitlines(),
                        fromfile=f"{filepath} (original)",
                        tofile=f"{filepath} (healed)",
                        lineterm="",
                    )
                )
                return HealResult(
                    healed=True,
                    iterations=it,
                    original_source=raw_source,
                    healed_source=current,
                    changes=changes,
                    report=report,
                    diff=diff_txt,
                )

        diff_txt = "\n".join(
            difflib.unified_diff(
                raw_source.splitlines(),
                current.splitlines(),
                fromfile=f"{filepath} (original)",
                tofile=f"{filepath} (attempt)",
                lineterm="",
            )
        )
        return HealResult(
            healed=bool(report.passed and not report.errors),
            iterations=len(changes),
            original_source=raw_source,
            healed_source=current,
            changes=changes,
            report=report,
            diff=diff_txt,
        )

    def _deterministic_step(
        self,
        current_raw: str,
        translated_src: str,
        language: str,
        report: VerificationReport,
        strategy: str,
        changes: List[str],
    ) -> Optional[str]:
        try:
            tree = ast.parse(translated_src, mode="exec")
        except SyntaxError:
            return None

        fn_map: Dict[str, ast.FunctionDef] = {
            s.name: s for s in tree.body if isinstance(s, ast.FunctionDef)
        }

        updated = current_raw
        modified_any = False

        for fn_res in report.functions:
            if fn_res.status != "FAILED":
                continue
            fn_ast = fn_map.get(fn_res.name)
            if fn_ast is None:
                continue

            repaired = self._repair_single_function(
                raw_source=updated,
                fn_res=fn_res,
                fn_ast=fn_ast,
                language=language,
                strategy=strategy,
            )
            if repaired is not None:
                desc, new_raw = repaired
                updated = new_raw
                changes.append(f"[{fn_res.name}] {desc}")
                modified_any = True

        return updated if modified_any else None

    def _repair_single_function(
        self,
        raw_source: str,
        fn_res: FunctionVerificationResult,
        fn_ast: ast.FunctionDef,
        language: str,
        strategy: str,
    ) -> Optional[Tuple[str, str]]:
        msg = fn_res.message

        # 1. Division / Modulo by zero
        if "Division by zero" in msg or "Modulo by zero" in msg:
            divisors = _extract_divisors_at_line(fn_ast, fn_res.line_no)
            if divisors:
                div_expr = divisors[0]
                if strategy == "code":
                    patched = _insert_guard_before_line(
                        raw_source, fn_res.name, fn_ast, fn_res.line_no,
                        language, f"{div_expr} == 0", fallback_ret="0",
                    )
                    if patched:
                        return f"Inserted zero-divisor guard for '{div_expr}'", patched
                patched = _insert_requires_in_raw(raw_source, fn_res.name, language, f"{div_expr} != 0")
                if patched:
                    return f"Added precondition '{div_expr} != 0'", patched

        # 2. Precondition of callee violated at call site
        m_pre = re.search(r"Precondition '(.+?)' of '(\w+)\(\)' violated at call site", msg)
        if m_pre:
            req_expr = m_pre.group(1)
            callee_name = m_pre.group(2)
            # Substitute caller args if possible
            call_node = self._find_call_node(fn_ast, callee_name, fn_res.line_no)
            callee_params = self._find_param_names_from_tree(raw_source, callee_name)
            guard = req_expr
            if call_node is not None and callee_params and len(call_node.args) == len(callee_params):
                arg_map = {
                    p: ast.parse(ast.unparse(a), mode="eval").body
                    for p, a in zip(callee_params, call_node.args)
                }
                guard = self._subst_names(req_expr, arg_map)

            if strategy == "code":
                patched = _insert_guard_before_line(
                    raw_source, fn_res.name, fn_ast, fn_res.line_no,
                    language, f"not ({guard})", fallback_ret="0",
                )
                if patched:
                    return f"Inserted call-site guard for '{callee_name}()'", patched

            patched = _insert_requires_in_raw(raw_source, fn_res.name, language, guard)
            if patched:
                return f"Added precondition '{guard}' for call to '{callee_name}()'", patched

        # 3. Postcondition violated
        m_post = re.search(r"Postcondition '(.+?)' violated", msg)
        if m_post:
            ens_expr = m_post.group(1)
            if strategy == "code":
                clamped = _rewrite_return_clamp(
                    raw_source, fn_res.name, fn_ast, fn_res.line_no, language, ens_expr
                )
                if clamped:
                    return f"Inserted clamping branch for '{ens_expr}'", clamped

            ret_expr = _find_return_expr_at_line(fn_ast, fn_res.line_no)
            if ret_expr is not None:
                guard = _simplify_guard_from_ensures(ens_expr, ret_expr)
                patched = _insert_requires_in_raw(raw_source, fn_res.name, language, guard)
                if patched:
                    return f"Added precondition '{guard}' to satisfy '{ens_expr}'", patched

        # 4. Negative or OOB index
        m_neg_idx = re.search(r"Negative index on '(\w+)'", msg)
        if m_neg_idx:
            arr_name = m_neg_idx.group(1)
            idx_expr = self._find_subscript_index(fn_ast, arr_name, fn_res.line_no)
            if idx_expr:
                patched = _insert_requires_in_raw(raw_source, fn_res.name, language, f"{idx_expr} >= 0")
                if patched:
                    return f"Added precondition '{idx_expr} >= 0'", patched

        m_oob = re.search(r"Index out of bounds on '(\w+)'(?: \(length (\d+)\))?", msg)
        if m_oob:
            arr_name = m_oob.group(1)
            fixed_len = m_oob.group(2)
            idx_expr = self._find_subscript_index(fn_ast, arr_name, fn_res.line_no)
            if idx_expr:
                bound = fixed_len if fixed_len else f"len({arr_name})"
                patched = _insert_requires_in_raw(raw_source, fn_res.name, language, f"{idx_expr} < {bound}")
                if patched:
                    return f"Added precondition '{idx_expr} < {bound}'", patched

        # 5. Signed BitVec overflow / underflow / negation overflow
        m_bv = re.search(r"Signed (32|64)-bit", msg)
        if m_bv:
            width = int(m_bv.group(1))
            params = [a.arg for a in fn_ast.args.args]
            if not params:
                return None
            if "negation overflow" in msg or "abs() overflow" in msg:
                min_val = -(1 << (width - 1))
                cond = " and ".join(f"{p} > {min_val}" for p in params)
            elif "division overflow" in msg or "modulo overflow" in msg:
                min_val = -(1 << (width - 1))
                cond = f"{params[0]} > {min_val}" if params else "True"
            else:
                # Safe symmetric range for +, -, * without overflow
                has_mul = any(isinstance(n, ast.BinOp) and isinstance(n.op, ast.Mult) for n in ast.walk(fn_ast))
                if width == 32:
                    lim = 32767 if has_mul else 1073741823
                else:
                    lim = (1 << 30) if has_mul else (1 << 61)
                cond = " and ".join(f"{p} >= -{lim} and {p} <= {lim}" for p in params)
            patched = _insert_requires_in_raw(raw_source, fn_res.name, language, cond)
            if patched:
                return f"Added {width}-bit overflow-safe bounds on {', '.join(params)}", patched

        return None

    @staticmethod
    def _find_call_node(func_ast: ast.FunctionDef, callee_name: str, line_no: int) -> Optional[ast.Call]:
        for node in ast.walk(func_ast):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == callee_name
                and getattr(node, "lineno", 0) == line_no
            ):
                return node
        for node in ast.walk(func_ast):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == callee_name:
                return node
        return None

    def _find_param_names_from_tree(self, raw_source: str, func_name: str) -> List[str]:
        parsed = self._parser.parse(raw_source)
        if not parsed.success:
            return []
        try:
            tree = ast.parse(parsed.translated_src, mode="exec")
        except SyntaxError:
            return []
        for s in tree.body:
            if isinstance(s, ast.FunctionDef) and s.name == func_name:
                return [a.arg for a in s.args.args]
        return []

    @staticmethod
    def _subst_names(expr_str: str, mapping: Dict[str, ast.expr]) -> str:
        try:
            tree = ast.parse(expr_str, mode="eval").body
        except SyntaxError:
            return expr_str

        class _Sub(ast.NodeTransformer):
            def visit_Name(self, node: ast.Name) -> ast.AST:
                return mapping.get(node.id, node)

        out = _Sub().visit(tree)
        ast.fix_missing_locations(out)
        return ast.unparse(out)

    @staticmethod
    def _find_subscript_index(func_ast: ast.FunctionDef, arr_name: str, line_no: int) -> Optional[str]:
        for node in ast.walk(func_ast):
            if (
                isinstance(node, ast.Subscript)
                and isinstance(node.value, ast.Name)
                and node.value.id == arr_name
                and getattr(node, "lineno", 0) == line_no
            ):
                return ast.unparse(node.slice)
        for node in ast.walk(func_ast):
            if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id == arr_name:
                return ast.unparse(node.slice)
        return None

    def _llm_step(
        self,
        current_raw: str,
        language: str,
        report: VerificationReport,
        changes: List[str],
    ) -> Optional[str]:
        """Optional LLM-backed repair using local AIEngine when available."""
        import warnings
        from nithinlang.ai_engine import AIEngine
        from nithinlang.cli import _extract_nl_function_snippet

        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            ai = AIEngine()

        if ai._backend == "stub":
            return None

        updated = current_raw
        for fn in report.functions:
            if fn.status != "FAILED":
                continue
            snippet = _extract_nl_function_snippet(updated, fn.name)
            prompt = (
                f"Fix this NithinLang ({language}) function that failed Z3 verification.\n"
                f"Failure: {fn.message}\nCounterexample: {fn.counterexample}\n\n"
                f"{snippet}\n\nReturn ONLY the fixed function code in {language}."
            )
            suggestion = ai.ai_adugu(prompt, max_tokens=256, temperature=0.1).strip()
            if not suggestion or suggestion.startswith("[NithinLang Error]"):
                continue
            if suggestion.startswith("```"):
                lines = suggestion.splitlines()
                lines = [l for l in lines if not l.strip().startswith("```")]
                suggestion = "\n".join(lines).strip()
            if snippet in updated and suggestion != snippet:
                updated = updated.replace(snippet, suggestion, 1)
                changes.append(f"[{fn.name}] Applied LLM repair suggestion")
                return updated
        return None


__all__ = ["TruthHealer", "HealResult"]
