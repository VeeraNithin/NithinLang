# src/nithinlang/cli.py
"""
NithinLang Command-Line Interface & Package Manager
=====================================================

Global command: `nithin`

Subcommands
-----------
  nithin run        <file.nl>      Run a NithinLang program
  nithin verify     <file.nl>      Formally verify contracts & safety (Truth Layer)
  nithin heal       <file.nl>      Auto-heal failing contracts/code until PROVED
  nithin emit-c     <file.nl>      Emit verified standalone C99 / ESP32 code
  nithin emit-wasm  <file.nl>      Compile verified code to WebAssembly (.wasm)
  nithin playground                Launch interactive browser Proof & WASM IDE
  nithin ai-prompt                 Print universal AI system prompt for NithinLang
  nithin init-ai                   Install SKILL.md and AGENTS.md into a workspace
  nithin build      <file.nl>      Build a standalone EXE (Windows)
  nithin build-apk <file.nl>       Build an Android APK (Requires Linux/WSL)
  nithin check     <file.nl>       Syntax-check without running
  nithin new       <project_name>  Scaffold a new project
  nithin info      <file.nl>       Show parse metadata
  nithin version                   Print version info
  nithin langs                     List supported languages
  nithin bench     <file.nl>       Run + display execution timing
  nithin ai-status                 Check local AI brain status
  nithin repl                      Start the interactive NithinLang shell
"""

from __future__ import annotations

import os
import sys
import time
import textwrap
import subprocess
import platform
from typing import Optional

# ── Third-party ──────────────────────────────────────────────────────────
try:
    import click
    _CLICK = True
except ImportError:
    _CLICK = False

try:
    from rich.console   import Console
    from rich.panel     import Panel
    from rich.table     import Table
    from rich.text      import Text
    from rich.progress  import Progress, SpinnerColumn, TextColumn
    _RICH = True
except ImportError:
    _RICH = False

# ── NithinLang internals ──────────────────────────────────────────────────
from nithinlang             import __version__
from nithinlang.parser      import NithinParser
from nithinlang.compiler    import NithinCompiler
from nithinlang.verifier    import (
    TruthVerifier,
    VerificationReport,
    export_certificate,
    verify_certificate,
)
from nithinlang.c_emitter   import CEmitter, CEmissionError
from nithinlang.wasm_emitter import WasmEmitter, WasmEmissionError
from nithinlang.healer      import TruthHealer
from nithinlang.playground  import serve_playground
from nithinlang.ai_spec     import NITHINLANG_AI_PROMPT, install_ai_files
from nithinlang.dicts       import list_languages

try:
    from nithinlang.n_loader import NLoader
    _NLOADER_AVAILABLE = True
except ImportError:
    _NLOADER_AVAILABLE = False


# ---------------------------------------------------------------------------
# Console helper & Styling
# ---------------------------------------------------------------------------

if _RICH:
    _console = Console(highlight=True)
    def _print(msg: str, style: str = "") -> None:
        _console.print(msg, style=style)
    def _print_error(msg: str) -> None:
        _console.print(f"[bold red]✗[/bold red] {msg}")
    def _print_success(msg: str) -> None:
        _console.print(f"[bold green]✓[/bold green] {msg}")
    def _print_info(msg: str) -> None:
        _console.print(f"[bold cyan]ℹ[/bold cyan] {msg}")
    def _print_warning(msg: str) -> None:
        _console.print(f"[bold yellow]![/bold yellow] {msg}")
    def _print_banner() -> None:
        banner = Panel(
            f"[bold yellow]NithinLang CLI[/bold yellow] [white]v{__version__}[/white]\n"
            "[dim]100% Free · Open-Source · Zero-Cloud · Multi-Lingual · Ultra-Fast[/dim]\n"
            "[bold cyan]ENGINEERED BY NGI EMPIRE - POWERING BHARAT[/bold cyan]",
            border_style="bright_blue",
            expand=False,
        )
        _console.print(banner)
else:
    def _print(msg: str, style: str = "") -> None:       # type: ignore
        print(msg)
    def _print_error(msg: str) -> None:                  # type: ignore
        print(f"[ERROR] {msg}", file=sys.stderr)
    def _print_success(msg: str) -> None:                # type: ignore
        print(f"[OK] {msg}")
    def _print_info(msg: str) -> None:                   # type: ignore
        print(f"[INFO] {msg}")
    def _print_warning(msg: str) -> None:                # type: ignore
        print(f"[WARNING] {msg}")
    def _print_banner() -> None:                         # type: ignore
        print(f"NithinLang v{__version__} - NGI EMPIRE")

# ---------------------------------------------------------------------------
# CLI Commands
# ---------------------------------------------------------------------------

if _CLICK:

    @click.group(invoke_without_command=True)
    @click.version_option(__version__, "--version", "-V", prog_name="NithinLang", message="%(prog)s v%(version)s")
    @click.pass_context
    def main(ctx: click.Context) -> None:
        """NithinLang V3.0 — The Neuro-Symbolic Verified Compiler."""
        if ctx.invoked_subcommand is None:
            _print_banner()
            click.echo(ctx.get_help())

    @main.command("version")
    def cmd_version() -> None:
        """Print the installed NithinLang version."""
        click.echo(f"NithinLang v{__version__}")

    # =======================================================================
    # 1. RUN COMMAND
    # =======================================================================
    @main.command("run")
    @click.argument("filepath")
    @click.option("--verbose", "-v", is_flag=True, help="Enable verbose engine output")
    @click.option("--no-jit", is_flag=True, help="Disable LLVM JIT compilation")
    @click.option("--verify", is_flag=True, help="Run Truth Layer formal verification before execution")
    @click.option("--runtime-checks", is_flag=True, help="Enforce contract clauses as runtime assertions")
    def cmd_run(filepath: str, verbose: bool, no_jit: bool, verify: bool, runtime_checks: bool) -> None:
        """Run a NithinLang (.nl) file."""
        code = _execute_file(
            filepath,
            verbose=verbose,
            jit=not no_jit,
            verify=verify,
            runtime_checks=runtime_checks,
        )
        sys.exit(code)

    # =======================================================================
    # 1b. VERIFY COMMAND (Truth Layer v1)
    # =======================================================================
    @main.command("verify")
    @click.argument("filepath", type=click.Path(exists=True))
    @click.option("--fix", is_flag=True, help="Ask local AI (Ollama) to suggest a fix for failed proofs")
    @click.option("--write", is_flag=True, help="Write AI-suggested fix to the file (use with --fix)")
    @click.option("--cert", is_flag=True, help="Write a tamper-evident .proof.json certificate on pass")
    @click.option("--check-cert", "check_cert_path", type=click.Path(exists=True), default=None, help="Verify an existing .proof.json certificate against this file")
    @click.option("--bitvec", type=click.Choice(["32", "64"]), default=None, help="Verify using fixed-width signed bit-vectors (32 or 64 bit)")
    def cmd_verify(filepath: str, fix: bool, write: bool, cert: bool, check_cert_path: Optional[str], bitvec: Optional[str]) -> None:
        """Formally verify contracts & safety properties using Z3 (Truth Layer)."""
        _print_banner()

        if check_cert_path is not None:
            ok, msg = verify_certificate(filepath, check_cert_path)
            if ok:
                _print_success(msg)
                sys.exit(0)
            else:
                _print_error(msg)
                sys.exit(1)

        bv_width = int(bitvec) if bitvec else None
        bv_label = f" [BitVec-{bv_width}]" if bv_width else ""
        _print_info(f"Verifying '{filepath}' with Truth Layer (Z3{bv_label})...")

        parser = NithinParser()
        result = parser.parse_file(filepath)

        if not result.success:
            _print_error(f"Failed to parse '{filepath}':")
            for err in result.errors:
                _print_error(str(err))
            sys.exit(1)

        verifier = TruthVerifier()
        report = verifier.verify(result.translated_src, bitvec=bv_width)

        if report.errors:
            for err in report.errors:
                _print_error(err)
            sys.exit(1)

        _render_verification_report(filepath, report)

        if report.passed:
            _print_success(f"Truth Layer PASSED in {report.elapsed_ms:.2f} ms.")
            if cert:
                cert_path = export_certificate(filepath, result.raw_source, report)
                _print_success(f"Proof certificate written: {cert_path}")
            sys.exit(0)

        _print_error(f"Truth Layer FAILED in {report.elapsed_ms:.2f} ms.")
        if fix:
            _suggest_ai_fixes(filepath, result.raw_source, result.language, report, write=write)
        sys.exit(1)

    # =======================================================================
    # 1c. EMIT-C COMMAND (Verified C99 / ESP32 Emitter)
    # =======================================================================
    @main.command("emit-c")
    @click.argument("filepath", type=click.Path(exists=True))
    @click.option("--out", "-o", "out_path", default=None, help="Output C/header path")
    @click.option("--esp32", is_flag=True, help="Emit Arduino/ESP32-safe embedded C/C++ header")
    @click.option("--bitvec", type=click.Choice(["32", "64"]), default=None, help="Verify using fixed-width signed bit-vectors (32 or 64 bit)")
    @click.option("--unsafe-skip-verify", is_flag=True, help="Bypass Truth Layer verification gate (unsafe)")
    def cmd_emit_c(filepath: str, out_path: Optional[str], esp32: bool, bitvec: Optional[str], unsafe_skip_verify: bool) -> None:
        """Compile verified NithinLang functions into standalone C99 or ESP32 code."""
        _print_banner()
        parser = NithinParser()
        result = parser.parse_file(filepath)

        if not result.success:
            _print_error(f"Failed to parse '{filepath}':")
            for err in result.errors:
                _print_error(str(err))
            sys.exit(1)

        bv_width = int(bitvec) if bitvec else None
        report: Optional[VerificationReport] = None
        if unsafe_skip_verify:
            _print_warning("BYPASSING Truth Layer verification (--unsafe-skip-verify). Emitted C is unverified!")
        else:
            report = TruthVerifier().verify(result.translated_src, bitvec=bv_width)
            if report.errors:
                for err in report.errors:
                    _print_error(err)
                sys.exit(1)
            if not report.passed:
                _render_verification_report(filepath, report)
                _print_error("C emission blocked: Truth Layer verification failed.")
                sys.exit(1)

        stem = os.path.splitext(filepath)[0]
        target_path = out_path or (f"{stem}_esp32.h" if esp32 else f"{stem}.c")

        try:
            c_code = CEmitter().emit(
                translated_src=result.translated_src,
                raw_source=result.raw_source,
                report=report,
                esp32=esp32,
                allow_unverified=unsafe_skip_verify,
                source_name=os.path.basename(filepath),
            )
        except CEmissionError as exc:
            _print_error(str(exc))
            sys.exit(1)

        with open(target_path, "w", encoding="utf-8") as fh:
            fh.write(c_code)

        proved_count = sum(1 for fn in (report.functions if report else []) if fn.status == "PROVED")
        proof_ms = f"{report.elapsed_ms:.2f} ms" if report else "SKIPPED"
        if _RICH:
            table = Table(title="C99 / ESP32 Code Emission", border_style="green" if not unsafe_skip_verify else "yellow")
            table.add_column("Property", style="cyan")
            table.add_column("Value", style="white")
            table.add_row("Target Mode", "ESP32 / Arduino (int32_t / float)" if esp32 else "Standard C99 (int64_t / double)")
            table.add_row("Functions Proved", str(proved_count))
            table.add_row("Proof Time", proof_ms)
            table.add_row("Output File", target_path)
            _console.print(table)
        else:
            _print_success(f"Emitted {target_path} (proved: {proved_count}, proof time: {proof_ms})")
        sys.exit(0)

    # =======================================================================
    # 1d. EMIT-WASM COMMAND (Zero-Dependency Verified WebAssembly)
    # =======================================================================
    @main.command("emit-wasm")
    @click.argument("filepath", type=click.Path(exists=True))
    @click.option("--out", "-o", "out_path", default=None, help="Output .wasm file path")
    @click.option("--bitvec", type=click.Choice(["32", "64"]), default=None, help="Explicit BitVec verification & WASM width (32 or 64)")
    @click.option("--i64", is_flag=True, help="Emit 64-bit i64 WebAssembly and verify with 64-bit BitVec")
    @click.option("--unbounded-int", is_flag=True, help="Verify with unbounded Int instead of default 32/64-bit BitVec")
    @click.option("--unsafe-skip-verify", is_flag=True, help="Bypass Truth Layer verification gate (unsafe)")
    def cmd_emit_wasm(filepath: str, out_path: Optional[str], bitvec: Optional[str], i64: bool, unbounded_int: bool, unsafe_skip_verify: bool) -> None:
        """Compile verified NithinLang functions into a standalone .wasm binary."""
        _print_banner()
        parser = NithinParser()
        result = parser.parse_file(filepath)

        if not result.success:
            _print_error(f"Failed to parse '{filepath}':")
            for err in result.errors:
                _print_error(str(err))
            sys.exit(1)

        wasm_bits = 64 if (i64 or bitvec == "64") else 32
        bv_width: Optional[int] = None if unbounded_int else (int(bitvec) if bitvec else wasm_bits)

        report: Optional[VerificationReport] = None
        if unsafe_skip_verify:
            _print_warning("BYPASSING Truth Layer verification (--unsafe-skip-verify). Emitted WASM is unverified!")
        else:
            report = TruthVerifier().verify(result.translated_src, bitvec=bv_width)
            if report.errors:
                for err in report.errors:
                    _print_error(err)
                sys.exit(1)
            if not report.passed:
                _render_verification_report(filepath, report)
                _print_error("WASM emission blocked: Truth Layer verification failed.")
                sys.exit(1)

        stem = os.path.splitext(filepath)[0]
        target_path = out_path or f"{stem}.wasm"

        try:
            artifact = WasmEmitter().emit(
                translated_src=result.translated_src,
                report=report,
                bitvec=bv_width,
                wasm_bits=wasm_bits,
                allow_unverified=unsafe_skip_verify,
            )
        except WasmEmissionError as exc:
            _print_error(str(exc))
            sys.exit(1)

        with open(target_path, "wb") as fh:
            fh.write(artifact.wasm_bytes)

        sigs_str = ", ".join(
            f"{s.name}({', '.join(s.param_types)}) -> {s.return_type}"
            for s in artifact.signatures
        )
        proof_ms = f"{artifact.elapsed_ms:.2f} ms" if not unsafe_skip_verify else "SKIPPED"
        if _RICH:
            table = Table(title="WebAssembly 1.0 Binary Emission", border_style="green" if not unsafe_skip_verify else "yellow")
            table.add_column("Property", style="cyan")
            table.add_column("Value", style="white")
            table.add_row("Output File", target_path)
            table.add_row("Binary Size", f"{len(artifact.wasm_bytes)} bytes")
            table.add_row("Proof Time", proof_ms)
            table.add_row("Exported Functions", sigs_str or "(none)")
            _console.print(table)
        else:
            _print_success(f"Emitted {target_path} ({len(artifact.wasm_bytes)} bytes): {sigs_str}")
        sys.exit(0)

    # =======================================================================
    # 1e. HEAL COMMAND (Closed-Loop Self-Healing Verifier)
    # =======================================================================
    @main.command("heal")
    @click.argument("filepath", type=click.Path(exists=True))
    @click.option("--max-iters", default=4, show_default=True, help="Maximum repair iterations")
    @click.option("--strategy", type=click.Choice(["contract", "code"]), default="contract", show_default=True, help="Synthesize requires contracts or defensive code guards")
    @click.option("--llm", "use_llm", is_flag=True, help="Also consult local AI (AIEngine) if deterministic repair stalls")
    @click.option("--write", is_flag=True, help="Write healed source back to file when PROVED")
    @click.option("--bitvec", type=click.Choice(["32", "64"]), default=None, help="Verify using 32/64-bit signed BitVec mode")
    def cmd_heal(filepath: str, max_iters: int, strategy: str, use_llm: bool, write: bool, bitvec: Optional[str]) -> None:
        """Automatically repair failing contracts/code until Z3 reports ✓ PROVED."""
        _print_banner()
        with open(filepath, "r", encoding="utf-8") as fh:
            raw_source = fh.read()

        bv_width = int(bitvec) if bitvec else None
        healer = TruthHealer(bitvec=bv_width)
        res = healer.heal(
            raw_source=raw_source,
            max_iters=max_iters,
            strategy=strategy,
            use_llm=use_llm,
            filepath=filepath,
        )

        if res.changes:
            for ch in res.changes:
                _print_info(ch)
        if res.diff:
            if _RICH:
                _console.print(Panel(res.diff, title="Self-Healing Diff", border_style="cyan"))
            else:
                print(res.diff)

        if res.report is not None and not res.report.errors:
            _render_verification_report(filepath, res.report)

        if res.healed:
            _print_success(f"✓ PROVED after {res.iterations} healing iteration(s)!")
            if write and res.healed_source != raw_source:
                with open(filepath, "w", encoding="utf-8") as fh:
                    fh.write(res.healed_source)
                _print_success(f"Updated '{filepath}' with verified repair.")
            sys.exit(0)

        _print_error("Could not fully heal all verification failures within max-iters.")
        sys.exit(1)

    # =======================================================================
    # 1f. PLAYGROUND COMMAND (Browser Proof & WASM IDE)
    # =======================================================================
    @main.command("playground")
    @click.option("--port", default=8765, show_default=True, help="Local port for the playground server")
    @click.option("--no-browser", is_flag=True, help="Do not automatically open a browser tab")
    def cmd_playground(port: int, no_browser: bool) -> None:
        """Launch the interactive local Proof & WebAssembly Playground."""
        _print_banner()
        serve_playground(port=port, open_browser=not no_browser)

    # =======================================================================
    # 1g. AI-PROMPT & INIT-AI COMMANDS (Universal AI Onboarding)
    # =======================================================================
    @main.command("ai-prompt")
    @click.option("--copy", "copy_to_clip", is_flag=True, help="Copy the prompt to the system clipboard")
    def cmd_ai_prompt(copy_to_clip: bool) -> None:
        """Print the universal NithinLang AI reference prompt to stdout."""
        click.echo(NITHINLANG_AI_PROMPT)
        if copy_to_clip:
            if _copy_text_to_clipboard(NITHINLANG_AI_PROMPT):
                click.echo("✓ Copied NithinLang AI prompt to clipboard.", err=True)
            else:
                click.echo("! Could not access system clipboard; copy from stdout above.", err=True)

    @main.command("init-ai")
    @click.option("--dir", "target_dir", default=".", show_default=True, help="Target workspace directory")
    def cmd_init_ai(target_dir: str) -> None:
        """Install skills/nithinlang/SKILL.md and AGENTS.md into a workspace."""
        _print_banner()
        written = install_ai_files(target_dir, include_claude_and_llms=False)
        _print_success(f"Initialized NithinLang AI discovery files in '{os.path.abspath(target_dir)}':")
        for label, path in written.items():
            _print_info(f"  {label}: {path}")

    # =======================================================================
    # 2. BENCHMARK COMMAND
    # =======================================================================
    @main.command("bench")
    @click.argument("filepath", type=click.Path(exists=True))
    @click.option("--no-jit", is_flag=True, help="Disable JIT to compare speeds")
    def cmd_bench(filepath: str, no_jit: bool) -> None:
        """Run + display execution timing."""
        _print_banner()
        _print_info(f"Benchmarking '{filepath}' (JIT: {'OFF' if no_jit else 'ON'})...")
        
        start_time = time.perf_counter()
        code = _execute_file(filepath, verbose=False, jit=not no_jit)
        end_time = time.perf_counter()
        
        if code == 0:
            elapsed = end_time - start_time
            _print_success(f"Execution finished successfully.")
            
            if _RICH:
                table = Table(title="Benchmark Results", border_style="cyan")
                table.add_column("Metric", style="white")
                table.add_column("Value", style="bold green")
                table.add_row("Total Time", f"{elapsed:.4f} seconds")
                table.add_row("Engine", "CPython" if no_jit else "LLVM + CPython")
                _console.print(table)
            else:
                _print_info(f"Total Time: {elapsed:.4f} seconds")
        else:
            _print_error("Execution failed during benchmark.")

    # =======================================================================
    # 3. CHECK COMMAND
    # =======================================================================
    @main.command("check")
    @click.argument("filepath", type=click.Path(exists=True))
    def cmd_check(filepath: str) -> None:
        """Syntax-check a .nl file without running it."""
        _print_banner()
        _print_info(f"Analyzing {filepath}...")
        
        parser = NithinParser()
        result = parser.parse_file(filepath)
        
        if not result.success:
            _print_error(f"Failed to parse {filepath}. Found {len(result.errors)} errors:")
            for err in result.errors:
                _print_error(str(err))
            sys.exit(1)
            
        compiler = NithinCompiler()
        syntax_errors = compiler.check_syntax(result.translated_src)
        
        if not syntax_errors:
            _print_success(f"Perfect! No syntax errors found in '{filepath}'.")
        else:
            _print_error(f"Found {len(syntax_errors)} Python syntax errors after translation:")
            for err in syntax_errors:
                _print_error(err)
            sys.exit(1)

    # =======================================================================
    # 4. INFO COMMAND
    # =======================================================================
    @main.command("info")
    @click.argument("filepath", type=click.Path(exists=True))
    def cmd_info(filepath: str) -> None:
        """Show parse metadata and file stats."""
        _print_banner()
        parser = NithinParser()
        
        with open(filepath, "r", encoding="utf-8") as f:
            raw_content = f.read()
            
        result = parser.parse_file(filepath)
        
        if not result.success:
            _print_error("Cannot show info. File has parsing errors.")
            return

        if _RICH:
            table = Table(title=f"File Info: {filepath}", border_style="magenta")
            table.add_column("Property", style="cyan")
            table.add_column("Value", style="white")
            
            table.add_row("Detected Language", f"[bold green]{result.lang_detected.upper()}[/bold green]")
            table.add_row("Original Lines", str(len(raw_content.splitlines())))
            table.add_row("Original Bytes", f"{len(raw_content)} B")
            table.add_row("Translated Lines", str(len(result.translated_src.splitlines())))
            table.add_row("Translation Success", "[bold green]True[/bold green]")
            
            _console.print(table)
        else:
            _print_info(f"File: {filepath}")
            _print_info(f"Language: {result.lang_detected}")
            _print_info(f"Original Lines: {len(raw_content.splitlines())}")

    # =======================================================================
    # 5. NEW COMMAND (Project Scaffolding)
    # =======================================================================
    @main.command("new")
    @click.argument("project_name")
    def cmd_new(project_name: str) -> None:
        """Scaffold a new NithinLang project."""
        _print_banner()
        if os.path.exists(project_name):
            _print_error(f"Directory '{project_name}' already exists.")
            sys.exit(1)
            
        os.makedirs(project_name)
        main_file = os.path.join(project_name, "main.nl")
        readme_file = os.path.join(project_name, "README.md")
        
        # Write default main file
        with open(main_file, "w", encoding="utf-8") as f:
            f.write(textwrap.dedent("""\
                nithin
                lang+ english

                # Welcome to your new NithinLang Project!
                print("====================================")
                print("🚀 NGI EMPIRE - Project Initialized")
                print("====================================")

                # Your logic goes here...
                print("Hello World from NithinLang!")

                end nithin
            """))
            
        # Write default README
        with open(readme_file, "w", encoding="utf-8") as f:
            f.write(f"# {project_name}\n\nBuilt with NithinLang V{__version__} by NGI Empire.\n")

        _print_success(f"Project '{project_name}' created successfully!")
        _print_info(f"Next steps:")
        _print_info(f"  cd {project_name}")
        _print_info(f"  nithin run main.nl")

    # =======================================================================
    # 6. BUILD COMMAND (Windows EXE)
    # =======================================================================
    @main.command("build")
    @click.argument("filepath", type=click.Path(exists=True))
    def cmd_build(filepath: str) -> None:
        """Compile a .nl file into a standalone .EXE executable."""
        _print_banner()
        _print_info(f"Initiating NGI Build System for: {filepath}")
        _print_info("Bundling dependencies and assets for Windows EXE...")
        
        wrapper_name = "ngi_temp_wrapper.py"
        try:
            with open(wrapper_name, "w", encoding="utf-8") as f:
                f.write(f"""
import sys
import os
from nithinlang.parser import NithinParser
from nithinlang.compiler import NithinCompiler

def run_app():
    # Handle PyInstaller temp paths
    base_path = getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(__file__)))
    target_nl = os.path.join(base_path, "{filepath}")
    
    parser = NithinParser()
    res = parser.parse_file(target_nl)
    comp = NithinCompiler(jit_threshold=1)
    comp.compile_and_run(res)

if __name__ == "__main__":
    run_app()
                """)
            
            exe_name = os.path.splitext(os.path.basename(filepath))[0]
            cmd = [
                "pyinstaller", "--onefile", "--windowed",
                "--name", exe_name,
                "--add-data", f"{filepath}{';.' if platform.system() == 'Windows' else ':.'}",
                wrapper_name
            ]
            
            subprocess.check_call(cmd)
            _print_success(f"SUCCESS! Standalone EXE created in 'dist/{exe_name}.exe'")
            
        except Exception as e:
            _print_error(f"Build failed: {e}")
            _print_info("Make sure you have pyinstaller installed: pip install pyinstaller")
        finally:
            if os.path.exists(wrapper_name):
                os.remove(wrapper_name)

    # =======================================================================
    # 7. BUILD-APK COMMAND (Android App)
    # =======================================================================
    @main.command("build-apk")
    @click.argument("filepath", type=click.Path(exists=True))
    def cmd_build_apk(filepath: str) -> None:
        """Compile a .nl file into an Android APK using Buildozer (Linux/WSL only)."""
        _print_banner()
        _print_info(f"Initiating NGI Android Build System for: {filepath}")

        is_windows = platform.system() == "Windows"
        is_wsl = "microsoft-standard" in platform.release().lower()

        if is_windows and not is_wsl:
            _print_error("Android APK building requires Linux or WSL (Windows Subsystem for Linux).")
            _print_info("Please open your WSL terminal, run 'pip install buildozer', and try again.")
            return

        _print_info("Preparing Android wrapper...")
        wrapper_name = "main.py"
        try:
            with open(wrapper_name, "w", encoding="utf-8") as f:
                f.write(f"""
import sys
import os
from nithinlang.parser import NithinParser
from nithinlang.compiler import NithinCompiler

def run_app():
    target_nl = "{filepath}"
    if not os.path.exists(target_nl):
        print("Error: Target file not found.")
        sys.exit(1)
    parser = NithinParser()
    res = parser.parse_file(target_nl)
    comp = NithinCompiler(jit_threshold=1)
    comp.compile_and_run(res)

if __name__ == '__main__':
    run_app()
                """)

            _print_info("Checking for buildozer...")
            try:
                subprocess.run(["buildozer", "--version"], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            except (subprocess.CalledProcessError, FileNotFoundError):
                _print_error("Buildozer not found! Please install it first: pip install buildozer")
                _print_info("Note: Building APKs requires system dependencies like Cython, OpenJDK, and Android NDK.")
                return

            if not os.path.exists("buildozer.spec"):
                _print_info("Initializing buildozer.spec...")
                subprocess.run(["buildozer", "init"], check=True)
                
                with open("buildozer.spec", "r", encoding="utf-8") as f:
                    spec_content = f.read()
                
                spec_content = spec_content.replace(
                    "requirements = python3,kivy", 
                    "requirements = python3,pygame-ce,nithinlang"
                )
                
                with open("buildozer.spec", "w", encoding="utf-8") as f:
                    f.write(spec_content)

            _print_info("Building Android APK... This will take a while (10-20 mins on first run). Grab a coffee! ☕")
            subprocess.run(["buildozer", "android", "debug"], check=True)
            _print_success("SUCCESS! Android APK created successfully in the 'bin/' directory.")

        except subprocess.CalledProcessError as e:
            _print_error(f"Buildozer process failed with exit code: {e.returncode}")
            _print_info("Check the buildozer logs above for missing dependencies (e.g., SDK/NDK).")
        except Exception as e:
            _print_error(f"Android Build failed: {e}")

    # =======================================================================
    # 8. LANGS COMMAND
    # =======================================================================
    @main.command("langs")
    def cmd_langs() -> None:
        """List supported languages."""
        _print_banner()
        langs = list_languages()
        if _RICH:
            table = Table(title="Supported Languages", border_style="green")
            table.add_column("Language Name", style="cyan", justify="center")
            table.add_column("Status", style="bold green", justify="center")
            
            for lang in langs:
                table.add_row(lang.capitalize(), "Active")
                
            _console.print(table)
        else:
            _print_info(f"Supported Languages: {', '.join(langs)}")

    # =======================================================================
    # 9. AI-STATUS COMMAND
    # =======================================================================
    @main.command("ai-status")
    def cmd_ai_status() -> None:
        """Check AI Brain status."""
        _print_banner()
        if _NLOADER_AVAILABLE:
            loader = NLoader()
            status = loader.get_model_status()
            
            if _RICH:
                table = Table(title="NGI Neural Net Status", border_style="cyan")
                table.add_column("Component", style="white")
                table.add_column("State", style="bold yellow")
                
                table.add_row("Brain Status", f"[bold {'green' if status['status'] == 'Ready' else 'red'}]{status['status']}[/]")
                table.add_row("Model Path", status['path'])
                table.add_row("Inference Engine", status['engine'])
                _console.print(table)
            else:
                _print_success(f"AI Brain Status: {status['status']}")
                _print_info(f"Model Path: {status['path']}")
                _print_info(f"Engine: {status['engine']}")
        else:
            _print_error("N-Loader not available. Ensure llama-cpp-python is installed.")

    # =======================================================================
    # 10. REPL COMMAND (Interactive Shell)
    # =======================================================================
    @main.command("repl")
    def cmd_repl() -> None:
        """Start the interactive NithinLang shell."""
        _print_banner()
        _print_info("Starting NGI Interactive Shell (REPL)... Type 'exit()' to quit.")
        
        try:
            import readline  # Provides history and advanced line editing on Unix
        except ImportError:
            pass
            
        print("\n[ NithinLang Shell Active ]")
        
        while True:
            try:
                line = input("nl> ")
                if line.strip() in ("exit()", "quit()", "exit", "quit"):
                    break
                if not line.strip():
                    continue
                    
                # Create a temporary file string representation
                wrapper = f"nithin\nlang+ english\n{line}\nend nithin"
                
                parser = NithinParser()
                # Hack to parse string directly for REPL
                parser.src = wrapper
                res = parser._parse()
                
                if res.success:
                    compiler = NithinCompiler()
                    compiler._compile_and_execute(res.translated_src)
                else:
                    for err in res.errors:
                        _print_error(str(err))
                        
            except KeyboardInterrupt:
                print("\nType 'exit()' to leave the console.")
            except EOFError:
                break
            except Exception as e:
                _print_error(str(e))
                
        _print_info("Shell closed.")

# ---------------------------------------------------------------------------
# Execution Logic (Runner helper)
# ---------------------------------------------------------------------------

def _copy_text_to_clipboard(text: str) -> bool:
    """Best-effort cross-platform clipboard copy without external dependencies."""
    sys_name = platform.system()
    try:
        if sys_name == "Windows":
            subprocess.run(["clip"], input=text.encode("utf-16-le"), check=True)
            return True
        if sys_name == "Darwin":
            subprocess.run(["pbcopy"], input=text.encode("utf-8"), check=True)
            return True
        for cmd in (["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"], ["wl-copy"]):
            try:
                subprocess.run(cmd, input=text.encode("utf-8"), check=True)
                return True
            except FileNotFoundError:
                continue
    except Exception:
        pass
    try:
        import tkinter as tk
        root = tk.Tk()
        root.withdraw()
        root.clipboard_clear()
        root.clipboard_append(text)
        root.update()
        root.destroy()
        return True
    except Exception:
        return False


def _render_verification_report(filepath: str, report: VerificationReport) -> None:
    """Display a formatted verification report table."""
    if _RICH:
        table = Table(
            title=f"Truth Layer v1 Verification — {os.path.basename(filepath)}",
            caption=f"Elapsed: {report.elapsed_ms:.2f} ms",
            border_style="green" if report.passed else "red",
        )
        table.add_column("Function", style="cyan", no_wrap=True)
        table.add_column("Line", justify="right", style="dim")
        table.add_column("Obligations", justify="right", style="white")
        table.add_column("Status", no_wrap=True)
        table.add_column("Details / Counterexample", style="white")

        if not report.functions:
            table.add_row("(top-level)", "-", "0", "[bold green]✓ PROVED[/bold green]", "No functions to verify")
        else:
            for fn in report.functions:
                if fn.status == "PROVED":
                    status_str = "[bold green]✓ PROVED[/bold green]"
                elif fn.status == "FAILED":
                    status_str = "[bold red]✗ FAILED[/bold red]"
                else:
                    status_str = "[bold yellow]~ UNSUPPORTED[/bold yellow]"
                table.add_row(
                    fn.name,
                    str(fn.line_no or "-"),
                    str(fn.obligations_checked),
                    status_str,
                    fn.message,
                )
        _console.print(table)
    else:
        print(f"Verification Report for {filepath} ({report.elapsed_ms:.2f} ms):")
        for fn in report.functions:
            marker = "✓" if fn.status == "PROVED" else ("✗" if fn.status == "FAILED" else "~")
            print(f"  {marker} {fn.name} (line {fn.line_no}): {fn.status} [{fn.obligations_checked}] — {fn.message}")


def _extract_nl_function_snippet(raw_source: str, func_name: str) -> str:
    """Extract a function definition block from raw .nl source for AI fix prompts."""
    lines = raw_source.splitlines()
    start_idx: Optional[int] = None
    base_indent = 0
    for idx, line in enumerate(lines):
        stripped = line.lstrip()
        if any(
            stripped.startswith(f"{kw} {func_name}(")
            for kw in ("def", "cheyyandi", "kaam")
        ):
            start_idx = idx
            base_indent = len(line) - len(stripped)
            break

    if start_idx is None:
        return raw_source

    block = [lines[start_idx]]
    for line in lines[start_idx + 1:]:
        if not line.strip():
            block.append(line)
            continue
        indent = len(line) - len(line.lstrip())
        if indent <= base_indent:
            break
        block.append(line)
    return "\n".join(block)


def _suggest_ai_fixes(
    filepath: str,
    raw_source: str,
    language: str,
    report: VerificationReport,
    write: bool = False,
) -> None:
    """Use local AIEngine (Ollama / llama.cpp / HF) to propose fixes for failed functions."""
    import difflib
    import warnings
    from nithinlang.ai_engine import AIEngine

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        ai = AIEngine()

    if ai._backend == "stub":
        _print_warning(
            "Local AI backend not running — skipping --fix suggestion. "
            "Start Ollama (e.g., `ollama pull qwen2.5:1.5b`) and re-run `nithin verify --fix`."
        )
        return

    updated_source = raw_source
    for fn in report.functions:
        if fn.status != "FAILED":
            continue
        snippet = _extract_nl_function_snippet(raw_source, fn.name)
        prompt = (
            f"You are fixing a NithinLang ({language}) function that failed Z3 formal verification.\n"
            f"Failure: {fn.message}\n"
            f"Counterexample: {fn.counterexample}\n\n"
            f"Original function:\n```nithinlang\n{snippet}\n```\n\n"
            f"Return ONLY the corrected NithinLang function code in {language} syntax (no markdown fences, no extra text)."
        )
        _print_info(f"Asking local AI ({ai._backend}) for a fix for '{fn.name}'...")
        suggestion = ai.ai_adugu(prompt, max_tokens=256, temperature=0.2).strip()
        if suggestion.startswith("[NithinLang Error]") or not suggestion:
            _print_warning(f"Could not generate fix for '{fn.name}': {suggestion}")
            continue

        # Strip accidental markdown fences if model emitted them
        if suggestion.startswith("```"):
            lines = suggestion.splitlines()
            if lines and lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].startswith("```"):
                lines = lines[:-1]
            suggestion = "\n".join(lines).strip()

        diff = "\n".join(
            difflib.unified_diff(
                snippet.splitlines(),
                suggestion.splitlines(),
                fromfile=f"{filepath} ({fn.name})",
                tofile=f"{filepath} ({fn.name} fixed)",
                lineterm="",
            )
        )
        if _RICH:
            _console.print(Panel(diff or suggestion, title=f"AI Suggested Fix: {fn.name}", border_style="yellow"))
        else:
            print(f"\n--- AI Suggested Fix ({fn.name}) ---\n{diff or suggestion}\n")

        if write and snippet in updated_source:
            updated_source = updated_source.replace(snippet, suggestion, 1)

    if write and updated_source != raw_source:
        with open(filepath, "w", encoding="utf-8") as fh:
            fh.write(updated_source)
        _print_success(f"Applied AI-suggested fix to '{filepath}'. Re-run `nithin verify {filepath}` to confirm.")


def _execute_file(
    filepath: str,
    verbose: bool = False,
    jit: bool = True,
    dry_run: bool = False,
    verify: bool = False,
    runtime_checks: bool = False,
) -> int:
    if not os.path.isfile(filepath):
        if _RICH:
            _print_error(f"File not found: {filepath}")
        else:
            print(f"Error: File not found: {filepath}")
        return 1
    
    parser = NithinParser()
    result = parser.parse_file(filepath)
    
    if not result.success:
        for err in result.errors:
            if _RICH:
                _print_error(str(err))
            else:
                print(str(err))
        return 1

    if verify:
        report = TruthVerifier().verify(result.translated_src)
        if report.errors or not report.passed:
            if report.errors:
                for err in report.errors:
                    _print_error(err)
            else:
                _render_verification_report(filepath, report)
            _print_error("Execution blocked: Truth Layer verification failed.")
            return 1
        if verbose:
            _print_success(f"Truth Layer verified in {report.elapsed_ms:.2f} ms.")
        
    compiler = NithinCompiler(
        verbose=verbose,
        jit_threshold=1 if jit else 999999,
        verify=False,  # already verified above if requested
        runtime_checks=runtime_checks,
    )
    res = compiler.compile_and_run(result)
    if not res.success and res.errors:
        for err in res.errors:
            _print_error(err)
    return 0 if res.success else 1

if __name__ == "__main__":
    if _CLICK:
        main()
    else:
        print("Error: 'click' library is required to run NithinLang CLI.")
        sys.exit(1)