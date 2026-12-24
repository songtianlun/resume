#!/usr/bin/env python3
"""Local live-reload preview server for the LaTeX resume.

Watches `src/` for changes, recompiles with XeLaTeX (local TeX Live or Docker),
and pushes live updates to connected browsers over Server-Sent Events (SSE).
Uses only the Python 3 standard library.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import queue
import shutil
import signal
import subprocess
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict, List, Optional, Tuple

ROOT_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT_DIR / "src"
BUILD_DIR = ROOT_DIR / "build"
CACHE_DIR = BUILD_DIR / ".cache"
DIST_DIR = ROOT_DIR / "dist"
OUTPUT_PDF = DIST_DIR / "resume.pdf"
MAIN_TEX = "resume.tex"
DOCKER_IMAGE = os.environ.get("DOCKER_IMAGE", "ghcr.io/xu-cheng/texlive-alpine:latest")
LATEXMK_FLAGS = [
    "-xelatex",
    "-interaction=nonstopmode",
    "-halt-on-error",
    "-file-line-error",
    "-outdir=../build",
]

WATCH_EXTENSIONS = {
    ".tex",
    ".cls",
    ".sty",
    ".bib",
    ".bst",
    ".jpg",
    ".jpeg",
    ".png",
    ".pdf",
    ".otf",
    ".ttf",
}

INDEX_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Resume Live Preview</title>
  <style>
    :root {
      --bg: #111318;
      --bar: #1a1d24;
      --border: #2a2f3a;
      --text: #e6e9ef;
      --muted: #9aa3b2;
      --ok: #22c55e;
      --warn: #f59e0b;
      --err: #ef4444;
      --accent: #3b82f6;
    }
    * { box-sizing: border-box; }
    html, body {
      margin: 0;
      padding: 0;
      width: 100%;
      height: 100%;
      background: var(--bg);
      color: var(--text);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      overflow: hidden;
    }
    .layout {
      display: flex;
      flex-direction: column;
      height: 100vh;
    }
    header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      height: 48px;
      padding: 0 16px;
      background: var(--bar);
      border-bottom: 1px solid var(--border);
      font-size: 13px;
      flex-shrink: 0;
    }
    .left, .right {
      display: flex;
      align-items: center;
      gap: 12px;
    }
    .title {
      font-weight: 600;
      letter-spacing: 0.2px;
    }
    .badge {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 3px 10px;
      border-radius: 999px;
      font-size: 12px;
      font-weight: 500;
      background: #232834;
    }
    .dot {
      width: 8px;
      height: 8px;
      border-radius: 50%;
      background: var(--muted);
    }
    .badge.ok .dot { background: var(--ok); }
    .badge.building .dot { background: var(--warn); animation: pulse 1s infinite; }
    .badge.error .dot { background: var(--err); }
    @keyframes pulse {
      0%, 100% { opacity: 1; }
      50% { opacity: 0.35; }
    }
    .meta {
      color: var(--muted);
      font-variant-numeric: tabular-nums;
    }
    button, a.btn {
      appearance: none;
      border: 1px solid var(--border);
      background: #232834;
      color: var(--text);
      padding: 5px 11px;
      border-radius: 6px;
      font-size: 12px;
      cursor: pointer;
      text-decoration: none;
      transition: background 0.15s, border-color 0.15s;
    }
    button:hover, a.btn:hover {
      background: #2d3444;
      border-color: #3d4659;
    }
    main {
      position: relative;
      flex: 1;
      background: #2b2f38;
    }
    iframe {
      width: 100%;
      height: 100%;
      border: none;
      display: block;
    }
    #error-panel {
      display: none;
      position: absolute;
      left: 16px;
      right: 16px;
      bottom: 16px;
      max-height: 45%;
      overflow: auto;
      background: rgba(24, 16, 18, 0.96);
      border: 1px solid var(--err);
      border-radius: 8px;
      padding: 12px 14px;
      box-shadow: 0 12px 32px rgba(0, 0, 0, 0.5);
    }
    #error-panel.visible { display: block; }
    #error-panel .err-head {
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 8px;
      color: #fca5a5;
      font-weight: 600;
      font-size: 13px;
    }
    #error-log {
      margin: 0;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 12px;
      line-height: 1.5;
      color: #fecaca;
      white-space: pre-wrap;
      word-break: break-word;
    }
  </style>
</head>
<body>
  <div class="layout">
    <header>
      <div class="left">
        <span class="title">Resume Preview</span>
        <span id="status-badge" class="badge">
          <span class="dot"></span>
          <span id="status-text">Connecting...</span>
        </span>
        <span id="meta-text" class="meta"></span>
      </div>
      <div class="right">
        <button id="rebuild-btn" type="button">Rebuild</button>
        <a class="btn" href="/resume.pdf" target="_blank" rel="noopener">Open PDF</a>
        <a class="btn" href="/resume.pdf" download="resume.pdf">Download</a>
      </div>
    </header>
    <main>
      <iframe id="pdf-frame" title="Resume PDF Preview"></iframe>
      <div id="error-panel">
        <div class="err-head">
          <span>LaTeX Compilation Error</span>
          <button id="close-err" type="button">Hide</button>
        </div>
        <pre id="error-log"></pre>
      </div>
    </main>
  </div>
  <script>
    const badge = document.getElementById("status-badge");
    const statusText = document.getElementById("status-text");
    const metaText = document.getElementById("meta-text");
    const pdfFrame = document.getElementById("pdf-frame");
    const errorPanel = document.getElementById("error-panel");
    const errorLog = document.getElementById("error-log");
    const rebuildBtn = document.getElementById("rebuild-btn");
    const closeErr = document.getElementById("close-err");

    let currentVersion = 0;

    function applyState(state) {
      badge.className = "badge " + (state.status || "");
      if (state.status === "building") {
        statusText.textContent = "Building...";
      } else if (state.status === "ok") {
        statusText.textContent = "Ready";
      } else if (state.status === "error") {
        statusText.textContent = "Build Error";
      } else {
        statusText.textContent = state.status || "Idle";
      }

      const parts = [];
      if (state.engine) parts.push("engine: " + state.engine);
      if (state.duration !== null && state.duration !== undefined) {
        parts.push(state.duration.toFixed(2) + "s");
      }
      if (state.updated_at) parts.push("updated " + state.updated_at);
      metaText.textContent = parts.join(" · ");

      if (state.error) {
        errorLog.textContent = state.error;
        errorPanel.classList.add("visible");
      } else {
        errorPanel.classList.remove("visible");
      }

      if (state.version && state.version !== currentVersion && state.has_pdf) {
        currentVersion = state.version;
        pdfFrame.src = "/resume.pdf?v=" + state.version + "#view=FitH";
      }
    }

    closeErr.addEventListener("click", () => {
      errorPanel.classList.remove("visible");
    });

    rebuildBtn.addEventListener("click", () => {
      fetch("/rebuild", { method: "POST" }).catch(() => {});
    });

    function connect() {
      const es = new EventSource("/events");
      es.onmessage = (ev) => {
        try {
          applyState(JSON.parse(ev.data));
        } catch (e) {}
      };
      es.onerror = () => {
        badge.className = "badge";
        statusText.textContent = "Reconnecting...";
      };
    }

    connect();
  </script>
</body>
</html>
"""


def detect_engine(requested: str) -> str:
    if requested == "local":
        if not (shutil.which("latexmk") and shutil.which("xelatex")):
            raise SystemExit("Error: local engine requested, but latexmk/xelatex not found in PATH.")
        return "local"
    if requested == "docker":
        if not shutil.which("docker"):
            raise SystemExit("Error: docker engine requested, but docker not found in PATH.")
        return "docker"
    if shutil.which("latexmk") and shutil.which("xelatex"):
        return "local"
    if shutil.which("docker"):
        return "docker"
    raise SystemExit("Error: neither local latexmk+xelatex nor docker is available.")


def snapshot_src() -> Dict[str, Tuple[int, int]]:
    snap: Dict[str, Tuple[int, int]] = {}
    if not SRC_DIR.exists():
        return snap
    for path in SRC_DIR.rglob("*"):
        if not path.is_file():
            continue
        if path.suffix.lower() not in WATCH_EXTENSIONS:
            continue
        if path.name.startswith(".") or path.name.endswith("~"):
            continue
        try:
            st = path.stat()
            snap[str(path.relative_to(SRC_DIR))] = (st.st_mtime_ns, st.st_size)
        except OSError:
            continue
    return snap


def extract_error_summary(output: str) -> str:
    lines = output.splitlines()
    interesting: List[str] = []
    for idx, line in enumerate(lines):
        if (
            line.startswith("!")
            or ": error:" in line.lower()
            or (".tex:" in line and any(c.isdigit() for c in line))
            or "Emergency stop" in line
            or "Fatal error" in line
        ):
            start = max(0, idx - 1)
            end = min(len(lines), idx + 4)
            interesting.extend(lines[start:end])
            interesting.append("")
    if interesting:
        return "\n".join(interesting[-60:]).strip()
    return "\n".join(lines[-40:]).strip()


class BuildManager:
    def __init__(self, engine: str) -> None:
        self.engine = engine
        self._lock = threading.Lock()
        self._build_lock = threading.Lock()
        self._rebuild_event = threading.Event()
        self._force_next = False
        self._stop_event = threading.Event()
        self._clients: List[queue.Queue[str]] = []
        self._state: Dict[str, object] = {
            "status": "building",
            "engine": engine,
            "version": 1 if OUTPUT_PDF.exists() else 0,
            "has_pdf": OUTPUT_PDF.exists(),
            "duration": None,
            "updated_at": None,
            "error": None,
        }

    def get_state(self) -> Dict[str, object]:
        with self._lock:
            return dict(self._state)

    def subscribe(self) -> queue.Queue[str]:
        q: queue.Queue[str] = queue.Queue(maxsize=32)
        with self._lock:
            self._clients.append(q)
            initial = json.dumps(self._state, ensure_ascii=False)
        q.put(initial)
        return q

    def unsubscribe(self, q: queue.Queue[str]) -> None:
        with self._lock:
            if q in self._clients:
                self._clients.remove(q)

    def _update_state(self, **updates: object) -> None:
        with self._lock:
            self._state.update(updates)
            payload = json.dumps(self._state, ensure_ascii=False)
            clients = list(self._clients)
        for q in clients:
            try:
                q.put_nowait(payload)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(payload)
                except queue.Empty:
                    pass

    def trigger(self, force: bool = False, reason: str = "") -> None:
        if reason:
            print(f"[watch] {reason}", flush=True)
        with self._lock:
            if force:
                self._force_next = True
        self._rebuild_event.set()

    def stop(self) -> None:
        self._stop_event.set()
        self._rebuild_event.set()

    def _run_compile(self, force: bool) -> Tuple[bool, float, str]:
        BUILD_DIR.mkdir(parents=True, exist_ok=True)
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        DIST_DIR.mkdir(parents=True, exist_ok=True)

        latex_cmd = ["latexmk"]
        if force:
            latex_cmd.append("-g")
        latex_cmd.extend(LATEXMK_FLAGS)
        latex_cmd.append(MAIN_TEX)

        if self.engine == "local":
            cmd = latex_cmd
            cwd: Optional[Path] = SRC_DIR
        else:
            uid_gid = f"{os.getuid()}:{os.getgid()}"
            cmd = [
                "docker",
                "run",
                "--rm",
                "-u",
                uid_gid,
                "-e",
                "HOME=/tmp",
                "-e",
                "XDG_CACHE_HOME=/work/build/.cache",
                "-v",
                f"{ROOT_DIR}:/work",
                "-w",
                "/work/src",
                DOCKER_IMAGE,
                *latex_cmd,
            ]
            cwd = ROOT_DIR

        start = time.monotonic()
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
        )
        duration = time.monotonic() - start

        built_pdf = BUILD_DIR / "resume.pdf"
        if proc.returncode == 0 and built_pdf.exists():
            tmp_pdf = DIST_DIR / ".resume.pdf.tmp"
            shutil.copy2(built_pdf, tmp_pdf)
            os.replace(tmp_pdf, OUTPUT_PDF)
            return True, duration, ""

        return False, duration, extract_error_summary(proc.stdout or "Compilation failed.")

    def worker_loop(self) -> None:
        while not self._stop_event.is_set():
            self._rebuild_event.wait()
            if self._stop_event.is_set():
                break

            # Debounce rapid editor writes (e.g. atomic save / swap files)
            time.sleep(0.25)
            self._rebuild_event.clear()

            with self._lock:
                force = self._force_next
                self._force_next = False

            with self._build_lock:
                print("[build] Compiling src/resume.tex ...", flush=True)
                self._update_state(status="building")
                ok, duration, err = self._run_compile(force=force)
                ts = time.strftime("%H:%M:%S")
                if ok:
                    next_ver = int(self.get_state().get("version", 0)) + 1
                    print(f"[build] Done in {duration:.2f}s -> dist/resume.pdf", flush=True)
                    self._update_state(
                        status="ok",
                        version=next_ver,
                        has_pdf=True,
                        duration=duration,
                        updated_at=ts,
                        error=None,
                    )
                else:
                    print(f"[build] Failed in {duration:.2f}s:\n{err}", flush=True)
                    self._update_state(
                        status="error",
                        has_pdf=OUTPUT_PDF.exists(),
                        duration=duration,
                        updated_at=ts,
                        error=err,
                    )

    def watch_loop(self) -> None:
        prev = snapshot_src()
        while not self._stop_event.is_set():
            time.sleep(0.3)
            curr = snapshot_src()
            if curr != prev:
                changed = sorted(
                    {k for k in curr if curr.get(k) != prev.get(k)}
                    | {k for k in prev if k not in curr}
                )
                prev = curr
                summary = ", ".join(changed[:4])
                if len(changed) > 4:
                    summary += f" (+{len(changed) - 4} more)"
                self.trigger(force=False, reason=f"Changed: {summary}")


def make_handler(manager: BuildManager):
    class PreviewHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:
            return

        def _send_bytes(
            self,
            data: bytes,
            content_type: str,
            status: HTTPStatus = HTTPStatus.OK,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                self._send_bytes(INDEX_HTML.encode("utf-8"), "text/html; charset=utf-8")
                return

            if path == "/resume.pdf":
                if not OUTPUT_PDF.exists():
                    msg = html.escape("PDF not built yet.").encode("utf-8")
                    self._send_bytes(msg, "text/plain; charset=utf-8", HTTPStatus.NOT_FOUND)
                    return
                data = OUTPUT_PDF.read_bytes()
                self._send_bytes(data, "application/pdf")
                return

            if path == "/status":
                data = json.dumps(manager.get_state(), ensure_ascii=False).encode("utf-8")
                self._send_bytes(data, "application/json; charset=utf-8")
                return

            if path == "/events":
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.end_headers()

                q = manager.subscribe()
                try:
                    while True:
                        try:
                            payload = q.get(timeout=15.0)
                            chunk = f"data: {payload}\n\n".encode("utf-8")
                        except queue.Empty:
                            chunk = b": keep-alive\n\n"
                        self.wfile.write(chunk)
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                finally:
                    manager.unsubscribe(q)
                return

            self._send_bytes(b"Not Found", "text/plain; charset=utf-8", HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            path = self.path.split("?", 1)[0]
            if path == "/rebuild":
                manager.trigger(force=True, reason="Manual rebuild requested")
                self._send_bytes(b'{"ok":true}', "application/json; charset=utf-8")
                return
            self._send_bytes(b"Not Found", "text/plain; charset=utf-8", HTTPStatus.NOT_FOUND)

    return PreviewHandler


def main() -> int:
    parser = argparse.ArgumentParser(description="Live-reload LaTeX resume preview server")
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8080, help="HTTP port (default: 8080)")
    parser.add_argument(
        "--engine",
        choices=("auto", "local", "docker"),
        default="auto",
        help="LaTeX build engine (default: auto)",
    )
    args = parser.parse_args()

    engine = detect_engine(args.engine)
    manager = BuildManager(engine=engine)

    server = ThreadingHTTPServer((args.host, args.port), make_handler(manager))
    server.daemon_threads = True

    worker = threading.Thread(target=manager.worker_loop, daemon=True)
    watcher = threading.Thread(target=manager.watch_loop, daemon=True)
    worker.start()
    watcher.start()

    def handle_signal(signum: int, _frame: object) -> None:
        print("\n[dev] Shutting down...", flush=True)
        manager.stop()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    print(f"[dev] Engine:  {engine}", flush=True)
    print(f"[dev] Watch:   {SRC_DIR}", flush=True)
    print(f"[dev] Preview: http://{args.host}:{args.port}", flush=True)
    print("[dev] Press Ctrl+C to stop.", flush=True)

    manager.trigger(force=False, reason="Initial build")

    try:
        server.serve_forever()
    finally:
        manager.stop()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
