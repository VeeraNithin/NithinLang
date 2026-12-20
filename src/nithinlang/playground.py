# src/nithinlang/playground.py
"""
NithinLang Live Browser Proof & WASM Playground (`nithin playground`)
=====================================================================
Zero-dependency local HTTP server (Python stdlib `http.server`) serving an
interactive dark-mode IDE for verifying contracts with Z3, auto-healing bugs,
inspecting C99/ESP32 code, and executing verified WebAssembly right in-browser.
"""

from __future__ import annotations

import base64
import json
import os
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, Dict, List, Optional

from nithinlang.c_emitter import CEmissionError, CEmitter
from nithinlang.healer import TruthHealer
from nithinlang.parser import NithinParser
from nithinlang.verifier import TruthVerifier, VerificationReport
from nithinlang.wasm_emitter import WasmEmissionError, WasmEmitter


_EXAMPLES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "examples")
_PRESET_FILES = [
    "verified_telugu.nl",
    "verified_esp32_motor.nl",
    "verified_loop_proof.nl",
    "verified_bug_demo.nl",
]


def _serialize_report(report: Optional[VerificationReport]) -> Dict[str, Any]:
    if report is None:
        return {"passed": False, "elapsed_ms": 0.0, "errors": [], "functions": []}
    return {
        "passed": report.passed,
        "elapsed_ms": report.elapsed_ms,
        "errors": list(report.errors),
        "functions": [
            {
                "name": fn.name,
                "status": fn.status,
                "obligations_checked": fn.obligations_checked,
                "counterexample": fn.counterexample,
                "message": fn.message,
                "line_no": fn.line_no,
                "contracts": fn.contracts,
            }
            for fn in report.functions
        ],
    }


def handle_examples() -> Dict[str, Any]:
    items: List[Dict[str, str]] = []
    for fname in _PRESET_FILES:
        path = os.path.join(_EXAMPLES_DIR, fname)
        if os.path.isfile(path):
            with open(path, "r", encoding="utf-8") as fh:
                items.append({"name": fname, "source": fh.read()})
    return {"examples": items}


def handle_verify(payload: Dict[str, Any]) -> Dict[str, Any]:
    source = str(payload.get("source", ""))
    bitvec = payload.get("bitvec")
    if bitvec not in (None, 32, 64):
        return {"ok": False, "parse_ok": False, "passed": False, "errors": [f"Invalid bitvec: {bitvec}"], "functions": []}

    parsed = NithinParser().parse(source, filename="playground.nl")
    if not parsed.success:
        return {
            "ok": False,
            "parse_ok": False,
            "language": parsed.language,
            "passed": False,
            "elapsed_ms": 0.0,
            "errors": [str(e) for e in parsed.errors],
            "functions": [],
        }

    report = TruthVerifier().verify(parsed.translated_src, bitvec=bitvec)
    rep_dict = _serialize_report(report)
    return {
        "ok": True,
        "parse_ok": True,
        "language": parsed.language,
        **rep_dict,
    }


def handle_heal(payload: Dict[str, Any]) -> Dict[str, Any]:
    source = str(payload.get("source", ""))
    strategy = str(payload.get("strategy", "contract"))
    bitvec = payload.get("bitvec")
    max_iters = int(payload.get("max_iters", 4))

    res = TruthHealer(bitvec=bitvec).heal(
        raw_source=source,
        max_iters=max_iters,
        strategy=strategy,
        filepath="playground.nl",
    )
    lang_parsed = NithinParser().parse(res.healed_source, filename="playground.nl")
    rep_dict = _serialize_report(res.report)
    return {
        "ok": True,
        "healed": res.healed,
        "iterations": res.iterations,
        "healed_source": res.healed_source,
        "changes": res.changes,
        "diff": res.diff,
        "language": lang_parsed.language,
        **rep_dict,
    }


def handle_emit_wasm(payload: Dict[str, Any]) -> Dict[str, Any]:
    source = str(payload.get("source", ""))
    bitvec = payload["bitvec"] if "bitvec" in payload else 32
    esp32 = bool(payload.get("esp32", False))

    parsed = NithinParser().parse(source, filename="playground.nl")
    if not parsed.success:
        return {
            "ok": False,
            "passed": False,
            "error": "\n".join(str(e) for e in parsed.errors),
            "functions": [],
        }

    report = TruthVerifier().verify(parsed.translated_src, bitvec=bitvec)
    rep_dict = _serialize_report(report)
    if report.errors or not report.passed:
        return {
            "ok": False,
            "error": "Truth Layer verification failed — fix errors or click Auto-Heal before compiling.",
            **rep_dict,
        }

    try:
        wasm_art = WasmEmitter().emit(parsed.translated_src, report=report, bitvec=bitvec)
    except WasmEmissionError as exc:
        return {"ok": False, "error": str(exc), **rep_dict}

    c_code = ""
    try:
        c_code = CEmitter().emit(
            parsed.translated_src,
            raw_source=parsed.raw_source,
            report=report,
            esp32=esp32,
            source_name="playground.nl",
        )
    except CEmissionError as exc:
        c_code = f"/* C emission note: {exc} */"

    return {
        "ok": True,
        "language": parsed.language,
        "wasm_base64": base64.b64encode(wasm_art.wasm_bytes).decode("ascii"),
        "wasm_size": len(wasm_art.wasm_bytes),
        "signatures": [
            {
                "name": sig.name,
                "param_names": sig.param_names,
                "param_types": sig.param_types,
                "return_type": sig.return_type,
            }
            for sig in wasm_art.signatures
        ],
        "c_code": c_code,
        **rep_dict,
    }


_PLAYGROUND_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>NithinLang v__NL_VERSION__ — Truth Layer &amp; WASM Playground</title>
  <style>
    :root {
      --bg: #0b0f17;
      --panel: #131a26;
      --border: #253047;
      --text: #e6edf7;
      --muted: #8b9bb4;
      --accent: #38bdf8;
      --green: #22c55e;
      --red: #ef4444;
      --yellow: #eab308;
      --purple: #a855f7;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      min-height: 100vh;
      display: flex;
      flex-direction: column;
    }
    header {
      padding: 14px 22px;
      border-bottom: 1px solid var(--border);
      background: #0f1520;
      display: flex;
      align-items: center;
      justify-content: space-between;
      flex-wrap: wrap;
      gap: 12px;
    }
    .brand { font-weight: 700; font-size: 1.05rem; letter-spacing: 0.2px; }
    .brand span { color: var(--accent); }
    .toolbar { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
    select, button, input {
      background: #1a2333;
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 7px 11px;
      font-size: 0.85rem;
    }
    button { cursor: pointer; font-weight: 600; transition: 0.15s; }
    button:hover { border-color: var(--accent); }
    .btn-verify { background: #0c4a6e; border-color: #0284c7; }
    .btn-heal { background: #4c1d95; border-color: #7c3aed; }
    .btn-wasm { background: #14532d; border-color: #16a34a; }
    main {
      flex: 1;
      display: grid;
      grid-template-columns: 1.15fr 1fr;
      gap: 14px;
      padding: 14px;
    }
    @media (max-width: 960px) { main { grid-template-columns: 1fr; } }
    .card {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 10px;
      display: flex;
      flex-direction: column;
      overflow: hidden;
    }
    .card-hdr {
      padding: 10px 14px;
      border-bottom: 1px solid var(--border);
      display: flex;
      justify-content: space-between;
      align-items: center;
      font-size: 0.85rem;
      font-weight: 600;
      color: var(--muted);
    }
    textarea#editor {
      width: 100%;
      flex: 1;
      min-height: 460px;
      background: #0d131d;
      color: #f1f5f9;
      border: none;
      padding: 14px;
      font-family: "JetBrains Mono", "Fira Code", Consolas, monospace;
      font-size: 0.9rem;
      line-height: 1.5;
      resize: vertical;
      outline: none;
    }
    .right-col { display: flex; flex-direction: column; gap: 14px; }
    .results-body { padding: 14px; font-size: 0.88rem; overflow-y: auto; max-height: 360px; }
    .badge {
      display: inline-block;
      padding: 2px 8px;
      border-radius: 999px;
      font-size: 0.75rem;
      font-weight: 700;
    }
    .b-proved { background: rgba(34,197,94,0.16); color: var(--green); border: 1px solid rgba(34,197,94,0.4); }
    .b-failed { background: rgba(239,68,68,0.16); color: var(--red); border: 1px solid rgba(239,68,68,0.4); }
    .b-unsup  { background: rgba(234,179,8,0.16); color: var(--yellow); border: 1px solid rgba(234,179,8,0.4); }
    .fn-row {
      padding: 10px;
      border: 1px solid var(--border);
      border-radius: 8px;
      margin-bottom: 8px;
      background: #0f1623;
    }
    .fn-top { display: flex; justify-content: space-between; align-items: center; margin-bottom: 4px; }
    .fn-msg { color: var(--muted); font-family: monospace; font-size: 0.82rem; white-space: pre-wrap; }
    pre.code-out {
      margin: 0;
      padding: 12px;
      background: #0d131d;
      color: #cbd5e1;
      font-family: Consolas, monospace;
      font-size: 0.8rem;
      overflow: auto;
      max-height: 240px;
      border-top: 1px solid var(--border);
    }
    .wasm-fn {
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
      align-items: center;
      padding: 8px 0;
      border-bottom: 1px solid var(--border);
    }
    .wasm-fn:last-child { border-bottom: none; }
    .wasm-fn input { width: 88px; padding: 5px 7px; }
    .wasm-out { color: var(--green); font-family: monospace; font-weight: 700; margin-left: 6px; }
  </style>
</head>
<body>
<header>
  <div class="brand">NithinLang <span>v__NL_VERSION__</span> — Neuro-Symbolic Truth Layer &amp; WASM Playground</div>
  <div class="toolbar">
    <select id="presetSelect" title="Load Example"></select>
    <select id="bitvecSelect" title="Bit-Vector Width">
      <option value="32" selected>32-bit Hardware BitVec (Default)</option>
      <option value="64">64-bit Hardware BitVec</option>
      <option value="">Unbounded Int / Real</option>
    </select>
    <button class="btn-verify" onclick="runVerify()">Verify (Z3)</button>
    <button class="btn-heal" onclick="runHeal()">Auto-Heal</button>
    <button class="btn-wasm" onclick="runWasm()">Compile &amp; Run WASM</button>
  </div>
</header>
<main>
  <div class="card">
    <div class="card-hdr">
      <span>NithinLang Editor (.nl)</span>
      <span id="langBadge">lang: auto</span>
    </div>
    <textarea id="editor" spellcheck="false"></textarea>
  </div>
  <div class="right-col">
    <div class="card">
      <div class="card-hdr">
        <span>Truth Layer Verification Report</span>
        <span id="elapsedBadge">-</span>
      </div>
      <div class="results-body" id="verifyOut">Click <b>Verify (Z3)</b> to prove contracts.</div>
    </div>
    <div class="card">
      <div class="card-hdr">
        <span>Browser WebAssembly Sandbox &amp; C99 / ESP32 Preview</span>
        <span id="wasmBadge">-</span>
      </div>
      <div class="results-body" id="wasmRunners">Click <b>Compile &amp; Run WASM</b> to execute verified functions in-browser.</div>
      <pre class="code-out" id="cPreview">// Verified C99 / ESP32 output will appear here.</pre>
    </div>
  </div>
</main>
<script>
const editor = document.getElementById('editor');
const presetSelect = document.getElementById('presetSelect');
const bitvecSelect = document.getElementById('bitvecSelect');

function getBitvec() {
  const v = bitvecSelect.value;
  return v ? parseInt(v, 10) : null;
}

async function loadExamples() {
  const res = await fetch('/api/examples');
  const data = await res.json();
  presetSelect.innerHTML = '';
  for (const ex of (data.examples || [])) {
    const opt = document.createElement('option');
    opt.value = ex.source;
    opt.textContent = ex.name;
    presetSelect.appendChild(opt);
  }
  if (data.examples && data.examples.length) {
    editor.value = data.examples[0].source;
  }
}

function detectLanguage(src) {
  const m = String(src || '').match(/^\s*lang\+\s+(\w+)/im);
  return m ? m[1].toLowerCase() : 'auto';
}

function updateLangBadge(lang) {
  document.getElementById('langBadge').textContent = 'lang: ' + (lang && lang !== 'unknown' ? lang : detectLanguage(editor.value));
}

editor.addEventListener('input', () => updateLangBadge());

presetSelect.addEventListener('change', () => {
  editor.value = presetSelect.value;
  updateLangBadge();
  runVerify();
});

function renderReport(data) {
  updateLangBadge(data.language);
  document.getElementById('elapsedBadge').textContent = (data.elapsed_ms ?? 0).toFixed(2) + ' ms';
  const out = document.getElementById('verifyOut');
  if (data.errors && data.errors.length) {
    out.innerHTML = `<div class="fn-row"><span class="badge b-failed">ERROR</span><div class="fn-msg">${escapeHtml(data.errors.join('\n'))}</div></div>`;
    return;
  }
  if (!data.functions || !data.functions.length) {
    out.innerHTML = '<div class="fn-msg">No functions found to verify.</div>';
    return;
  }
  out.innerHTML = data.functions.map(fn => {
    const cls = fn.status === 'PROVED' ? 'b-proved' : (fn.status === 'FAILED' ? 'b-failed' : 'b-unsup');
    const icon = fn.status === 'PROVED' ? '✓ PROVED' : (fn.status === 'FAILED' ? '✗ FAILED' : '~ UNSUPPORTED');
    return `<div class="fn-row">
      <div class="fn-top"><strong>${escapeHtml(fn.name)}()</strong> <span class="badge ${cls}">${icon} (${fn.obligations_checked} checks)</span></div>
      <div class="fn-msg">${escapeHtml(fn.message || '')}</div>
    </div>`;
  }).join('');
}

async function runVerify() {
  const res = await fetch('/api/verify', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({source: editor.value, bitvec: getBitvec()})
  });
  const data = await res.json();
  renderReport(data);
}

async function runHeal() {
  const res = await fetch('/api/heal', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({source: editor.value, strategy: 'contract', bitvec: getBitvec()})
  });
  const data = await res.json();
  if (data.healed_source) editor.value = data.healed_source;
  renderReport(data);
  if (data.changes && data.changes.length) {
    const out = document.getElementById('verifyOut');
    out.innerHTML = `<div class="fn-row"><span class="badge b-proved">HEALED (${data.iterations} iter)</span><div class="fn-msg">${escapeHtml(data.changes.join('\n'))}</div></div>` + out.innerHTML;
  }
}

async function runWasm() {
  const res = await fetch('/api/emit-wasm', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({source: editor.value, bitvec: getBitvec(), esp32: true})
  });
  const data = await res.json();
  renderReport(data);
  const runners = document.getElementById('wasmRunners');
  if (!data.ok) {
    document.getElementById('wasmBadge').textContent = 'blocked';
    runners.innerHTML = `<div class="fn-msg" style="color:var(--red)">${escapeHtml(data.error || 'Failed')}</div>`;
    return;
  }
  document.getElementById('wasmBadge').textContent = `${data.wasm_size} bytes (.wasm)`;
  document.getElementById('cPreview').textContent = data.c_code || '';

  const raw = atob(data.wasm_base64);
  const bytes = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i);
  const { instance } = await WebAssembly.instantiate(bytes);

  runners.innerHTML = '';
  for (const sig of data.signatures) {
    const row = document.createElement('div');
    row.className = 'wasm-fn';
    const lbl = document.createElement('strong');
    lbl.textContent = `${sig.name}(${sig.param_names.join(', ')}) -> ${sig.return_type}`;
    row.appendChild(lbl);

    const inputs = sig.param_names.map((p, idx) => {
      const inp = document.createElement('input');
      inp.type = 'number';
      inp.value = idx === 0 ? '10' : '2';
      inp.placeholder = p;
      row.appendChild(inp);
      return inp;
    });

    const btn = document.createElement('button');
    btn.textContent = 'Run WASM';
    const outSpan = document.createElement('span');
    outSpan.className = 'wasm-out';
    btn.onclick = () => {
      try {
        const args = inputs.map((inp, idx) => sig.param_types[idx] === 'i64' ? BigInt(inp.value || 0) : Number(inp.value || 0));
        const val = instance.exports[sig.name](...args);
        outSpan.textContent = '= ' + val.toString();
      } catch (err) {
        outSpan.textContent = 'Error: ' + err.message;
      }
    };
    row.appendChild(btn);
    row.appendChild(outSpan);
    runners.appendChild(row);
  }
}

function escapeHtml(s) {
  return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}

loadExamples().then(runVerify);
</script>
</body>
</html>
"""


class PlaygroundRequestHandler(BaseHTTPRequestHandler):
    """HTTP handler for the NithinLang Proof & WASM Playground."""

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return  # Keep CLI output quiet unless needed

    def _send_json(self, data: Dict[str, Any], status: int = 200) -> None:
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/" or self.path.startswith("/index.html"):
            from nithinlang import __version__
            html = _PLAYGROUND_HTML.replace("__NL_VERSION__", __version__)
            body = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/api/examples":
            self._send_json(handle_examples())
        else:
            self._send_json({"error": "Not found"}, status=404)

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        raw_body = self.rfile.read(length) if length > 0 else b"{}"
        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except Exception as exc:
            self._send_json({"ok": False, "error": f"Invalid JSON: {exc}"}, status=400)
            return

        if self.path == "/api/verify":
            self._send_json(handle_verify(payload))
        elif self.path == "/api/heal":
            self._send_json(handle_heal(payload))
        elif self.path == "/api/emit-wasm":
            self._send_json(handle_emit_wasm(payload))
        else:
            self._send_json({"error": "Not found"}, status=404)


def create_playground_server(host: str = "127.0.0.1", port: int = 8765) -> HTTPServer:
    """Create and return the configured HTTPServer instance."""
    return HTTPServer((host, port), PlaygroundRequestHandler)


def serve_playground(host: str = "127.0.0.1", port: int = 8765, open_browser: bool = True) -> None:
    """Start the local playground server until interrupted."""
    server = create_playground_server(host=host, port=port)
    url = f"http://{host}:{server.server_port}"
    print(f"NithinLang Proof & WASM Playground running at {url} (Ctrl+C to stop)")
    if open_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


__all__ = [
    "PlaygroundRequestHandler",
    "create_playground_server",
    "serve_playground",
    "handle_examples",
    "handle_verify",
    "handle_heal",
    "handle_emit_wasm",
]
