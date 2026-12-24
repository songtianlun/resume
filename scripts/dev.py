#!/usr/bin/env python3
"""Local split-pane LaTeX editor and live-reload PDF preview server.

Provides an Overleaf-like local dev workflow at http://127.0.0.1:8080:
- Left pane:  in-browser editor for `src/*.tex`, `*.cls`, `*.sty` (with Chinese
              IME-friendly editing, Ctrl+S save, optional auto-save, and sync
              with external editors).
- Right pane: live-reloading PDF preview + compilation status and error log.

Watches `src/` for changes, recompiles with XeLaTeX (local TeX Live or Docker),
and pushes updates to connected browsers over Server-Sent Events (SSE).
Uses only the Python 3 standard library.
"""

from __future__ import annotations

import argparse
import hashlib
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
from urllib.parse import parse_qs, urlparse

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

EDITABLE_EXTENSIONS = {".tex", ".cls", ".sty"}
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
  <title>Resume Studio — Local Live Preview</title>
  <style>
    :root {
      --bg: #0f1117;
      --panel: #161922;
      --bar: #1a1e29;
      --border: #2a3040;
      --text: #e6e9ef;
      --muted: #8f99ad;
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
      gap: 10px;
      height: 46px;
      padding: 0 14px;
      background: var(--bar);
      border-bottom: 1px solid var(--border);
      font-size: 13px;
      flex-shrink: 0;
    }
    .group {
      display: flex;
      align-items: center;
      gap: 8px;
      min-width: 0;
    }
    .title {
      font-weight: 600;
      letter-spacing: 0.2px;
      white-space: nowrap;
    }
    select, button, a.btn {
      appearance: none;
      border: 1px solid var(--border);
      background: #232838;
      color: var(--text);
      padding: 4px 10px;
      border-radius: 6px;
      font-size: 12px;
      line-height: 1.4;
      cursor: pointer;
      text-decoration: none;
      white-space: nowrap;
      transition: background 0.15s, border-color 0.15s;
    }
    select { padding-right: 22px; }
    button:hover, a.btn:hover, select:hover {
      background: #2d3448;
      border-color: #3f4963;
    }
    button.primary {
      background: #2563eb;
      border-color: #3b82f6;
    }
    button.primary:hover {
      background: #1d4ed8;
    }
    button.active {
      background: #2d3852;
      border-color: var(--accent);
      color: #dbeafe;
    }
    .seg {
      display: inline-flex;
      border: 1px solid var(--border);
      border-radius: 6px;
      overflow: hidden;
    }
    .seg button {
      border: none;
      border-right: 1px solid var(--border);
      border-radius: 0;
      padding: 4px 9px;
    }
    .seg button:last-child { border-right: none; }
    .badge {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 3px 10px;
      border-radius: 999px;
      font-size: 12px;
      font-weight: 500;
      background: #232838;
      white-space: nowrap;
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
      font-size: 12px;
      font-variant-numeric: tabular-nums;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }
    .toggle-label {
      display: inline-flex;
      align-items: center;
      gap: 5px;
      font-size: 12px;
      color: var(--muted);
      cursor: pointer;
      user-select: none;
      white-space: nowrap;
    }
    .toggle-label input { margin: 0; cursor: pointer; }

    .workspace {
      display: flex;
      flex: 1;
      min-height: 0;
      position: relative;
    }
    .pane {
      display: flex;
      flex-direction: column;
      min-width: 0;
      min-height: 0;
      height: 100%;
    }
    #editor-pane {
      width: 48%;
      background: var(--panel);
    }
    #preview-pane {
      flex: 1;
      position: relative;
      background: #262a34;
    }
    .workspace.mode-editor #editor-pane { width: 100% !important; }
    .workspace.mode-editor #divider,
    .workspace.mode-editor #preview-pane { display: none; }
    .workspace.mode-preview #editor-pane,
    .workspace.mode-preview #divider { display: none; }

    #divider {
      width: 5px;
      cursor: col-resize;
      background: var(--border);
      flex-shrink: 0;
      transition: background 0.15s;
    }
    #divider:hover, #divider.dragging {
      background: var(--accent);
    }

    #disk-banner {
      display: none;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      padding: 6px 12px;
      background: #2c2416;
      border-bottom: 1px solid #854d0e;
      color: #fde68a;
      font-size: 12px;
    }
    #disk-banner.visible { display: flex; }

    .editor-wrap {
      display: flex;
      flex: 1;
      min-height: 0;
      overflow: hidden;
      position: relative;
    }
    #gutter {
      width: 48px;
      padding: 12px 8px 12px 4px;
      background: #12151d;
      border-right: 1px solid var(--border);
      color: #5b6478;
      text-align: right;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, "Liberation Mono", monospace;
      font-size: 13px;
      line-height: 1.6;
      user-select: none;
      overflow: hidden;
      flex-shrink: 0;
      white-space: pre;
    }
    #editor {
      flex: 1;
      width: 100%;
      height: 100%;
      border: none;
      outline: none;
      resize: none;
      padding: 12px 14px;
      background: var(--panel);
      color: var(--text);
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, "Liberation Mono", monospace;
      font-size: 13px;
      line-height: 1.6;
      tab-size: 2;
      white-space: pre;
      overflow: auto;
    }
    .editor-footer {
      display: flex;
      align-items: center;
      justify-content: space-between;
      height: 28px;
      padding: 0 12px;
      background: #12151d;
      border-top: 1px solid var(--border);
      color: var(--muted);
      font-size: 11px;
      font-variant-numeric: tabular-nums;
      flex-shrink: 0;
    }
    .dirty-dot {
      display: inline-block;
      width: 7px;
      height: 7px;
      border-radius: 50%;
      background: var(--warn);
      margin-right: 6px;
      vertical-align: middle;
    }
    .dirty-dot.clean { background: var(--ok); }

    iframe {
      width: 100%;
      height: 100%;
      border: none;
      display: block;
    }
    body.dragging-split iframe {
      pointer-events: none;
    }
    #error-panel {
      display: none;
      position: absolute;
      left: 14px;
      right: 14px;
      bottom: 14px;
      max-height: 45%;
      overflow: auto;
      background: rgba(24, 15, 18, 0.96);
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
      <div class="group">
        <span class="title">Resume Studio</span>
        <select id="file-select" title="Select file to edit"></select>
        <button id="save-btn" class="primary" type="button" title="Save & Compile (Ctrl+S)">Save</button>
        <label class="toggle-label" title="Auto-save 1.2s after stopping typing">
          <input id="autosave-toggle" type="checkbox" checked />
          Auto-save
        </label>
        <span id="status-badge" class="badge">
          <span class="dot"></span>
          <span id="status-text">Connecting...</span>
        </span>
        <span id="meta-text" class="meta"></span>
      </div>
      <div class="group">
        <div class="seg" role="group" aria-label="Layout mode">
          <button type="button" data-mode="split" class="active">Split</button>
          <button type="button" data-mode="editor">Editor</button>
          <button type="button" data-mode="preview">Preview</button>
        </div>
        <button id="wrap-btn" type="button" title="Toggle line wrap">Wrap</button>
        <button id="rebuild-btn" type="button">Rebuild</button>
        <a class="btn" href="/resume.pdf" target="_blank" rel="noopener">Open PDF</a>
        <a class="btn" href="/resume.pdf" download="resume.pdf">Download</a>
      </div>
    </header>

    <div id="workspace" class="workspace mode-split">
      <section id="editor-pane" class="pane">
        <div id="disk-banner">
          <span>该文件已在外部被修改，当前编辑器有未保存改动。</span>
          <span>
            <button id="reload-disk-btn" type="button">加载磁盘版本</button>
            <button id="dismiss-disk-btn" type="button">忽略</button>
          </span>
        </div>
        <div class="editor-wrap">
          <div id="gutter" aria-hidden="true">1</div>
          <textarea id="editor" spellcheck="false" autocomplete="off" autocorrect="off" autocapitalize="off"></textarea>
        </div>
        <div class="editor-footer">
          <span id="save-indicator"><span class="dirty-dot clean"></span>Saved</span>
          <span id="cursor-info">Ln 1, Col 1 · 0 lines · Ctrl+S 保存并编译</span>
        </div>
      </section>

      <div id="divider" title="Drag to resize"></div>

      <section id="preview-pane" class="pane">
        <iframe id="pdf-frame" title="Resume PDF Preview"></iframe>
        <div id="error-panel">
          <div class="err-head">
            <span>LaTeX Compilation Error</span>
            <button id="close-err" type="button">Hide</button>
          </div>
          <pre id="error-log"></pre>
        </div>
      </section>
    </div>
  </div>

  <script>
    const workspace = document.getElementById("workspace");
    const editorPane = document.getElementById("editor-pane");
    const divider = document.getElementById("divider");
    const fileSelect = document.getElementById("file-select");
    const editor = document.getElementById("editor");
    const gutter = document.getElementById("gutter");
    const saveBtn = document.getElementById("save-btn");
    const autosaveToggle = document.getElementById("autosave-toggle");
    const saveIndicator = document.getElementById("save-indicator");
    const cursorInfo = document.getElementById("cursor-info");
    const diskBanner = document.getElementById("disk-banner");
    const reloadDiskBtn = document.getElementById("reload-disk-btn");
    const dismissDiskBtn = document.getElementById("dismiss-disk-btn");
    const wrapBtn = document.getElementById("wrap-btn");
    const badge = document.getElementById("status-badge");
    const statusText = document.getElementById("status-text");
    const metaText = document.getElementById("meta-text");
    const pdfFrame = document.getElementById("pdf-frame");
    const errorPanel = document.getElementById("error-panel");
    const errorLog = document.getElementById("error-log");
    const rebuildBtn = document.getElementById("rebuild-btn");
    const closeErr = document.getElementById("close-err");
    const modeButtons = document.querySelectorAll(".seg button[data-mode]");

    let currentFile = "resume.tex";
    let lastSavedContent = "";
    let lastSavedHash = "";
    let isDirty = false;
    let isComposing = false;
    let autosaveTimer = null;
    let currentVersion = 0;
    let lineWrap = false;

    // Restore layout preferences
    const savedWidth = localStorage.getItem("resume_split_width");
    if (savedWidth) editorPane.style.width = savedWidth;

    const savedAuto = localStorage.getItem("resume_autosave");
    if (savedAuto !== null) autosaveToggle.checked = savedAuto === "1";

    function setDirty(dirty, label) {
      isDirty = dirty;
      const text = label || (dirty ? "Unsaved changes" : "Saved");
      saveIndicator.innerHTML =
        '<span class="dirty-dot ' + (dirty ? "" : "clean") + '"></span>' + text;
    }

    function updateGutter() {
      const lines = editor.value.split("\\n").length;
      let out = "";
      for (let i = 1; i <= lines; i++) {
        out += i + (i < lines ? "\\n" : "");
      }
      gutter.textContent = out;
      updateCursorInfo(lines);
    }

    function updateCursorInfo(totalLines) {
      const pos = editor.selectionStart || 0;
      const before = editor.value.slice(0, pos);
      const line = before.split("\\n").length;
      const col = pos - before.lastIndexOf("\\n");
      const lines = totalLines || editor.value.split("\\n").length;
      cursorInfo.textContent = `Ln ${line}, Col ${col} · ${lines} lines · Ctrl+S 保存并编译`;
    }

    async function loadFileList() {
      const res = await fetch("/api/files");
      const data = await res.json();
      fileSelect.innerHTML = "";
      for (const name of data.files || []) {
        const opt = document.createElement("option");
        opt.value = name;
        opt.textContent = "src/" + name;
        fileSelect.appendChild(opt);
      }
      if ((data.files || []).includes(currentFile)) {
        fileSelect.value = currentFile;
      } else if ((data.files || []).length > 0) {
        currentFile = data.files[0];
        fileSelect.value = currentFile;
      }
    }

    async function loadFile(name, preserveScroll = false) {
      const prevScroll = editor.scrollTop;
      const res = await fetch("/api/file?name=" + encodeURIComponent(name));
      if (!res.ok) return;
      const data = await res.json();
      currentFile = data.name;
      editor.value = data.content;
      lastSavedContent = data.content;
      lastSavedHash = data.sha256 || "";
      setDirty(false, "Saved");
      diskBanner.classList.remove("visible");
      updateGutter();
      if (preserveScroll) {
        editor.scrollTop = prevScroll;
        gutter.scrollTop = prevScroll;
      }
    }

    async function saveFile() {
      if (autosaveTimer) {
        clearTimeout(autosaveTimer);
        autosaveTimer = null;
      }
      const content = editor.value;
      setDirty(true, "Saving...");
      try {
        const res = await fetch("/api/file", {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name: currentFile, content }),
        });
        if (!res.ok) {
          const msg = await res.text();
          setDirty(true, "Save failed: " + msg);
          return;
        }
        const data = await res.json();
        lastSavedContent = content;
        lastSavedHash = data.sha256 || "";
        diskBanner.classList.remove("visible");
        setDirty(editor.value !== lastSavedContent, editor.value === lastSavedContent ? "Saved" : "Unsaved changes");
      } catch (e) {
        setDirty(true, "Save error");
      }
    }

    function scheduleAutoSave() {
      if (!autosaveToggle.checked || isComposing) return;
      if (autosaveTimer) clearTimeout(autosaveTimer);
      autosaveTimer = setTimeout(() => {
        if (isDirty && !isComposing) saveFile();
      }, 1200);
    }

    editor.addEventListener("compositionstart", () => { isComposing = true; });
    editor.addEventListener("compositionend", () => {
      isComposing = false;
      if (editor.value !== lastSavedContent) {
        setDirty(true);
        updateGutter();
        scheduleAutoSave();
      }
    });

    editor.addEventListener("input", () => {
      setDirty(editor.value !== lastSavedContent);
      updateGutter();
      scheduleAutoSave();
    });

    editor.addEventListener("scroll", () => {
      gutter.scrollTop = editor.scrollTop;
    });

    editor.addEventListener("click", () => updateCursorInfo());
    editor.addEventListener("keyup", () => updateCursorInfo());

    editor.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
        e.preventDefault();
        saveFile();
        return;
      }
      if (e.key === "Tab") {
        e.preventDefault();
        const start = editor.selectionStart;
        const end = editor.selectionEnd;
        const val = editor.value;
        editor.value = val.slice(0, start) + "  " + val.slice(end);
        editor.selectionStart = editor.selectionEnd = start + 2;
        setDirty(editor.value !== lastSavedContent);
        updateGutter();
        scheduleAutoSave();
      }
    });

    document.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
        e.preventDefault();
        saveFile();
      }
    });

    saveBtn.addEventListener("click", saveFile);
    autosaveToggle.addEventListener("change", () => {
      localStorage.setItem("resume_autosave", autosaveToggle.checked ? "1" : "0");
      if (autosaveToggle.checked && isDirty) scheduleAutoSave();
    });

    fileSelect.addEventListener("change", async () => {
      const next = fileSelect.value;
      if (isDirty && !confirm("当前文件有未保存修改，确定切换并放弃更改吗？")) {
        fileSelect.value = currentFile;
        return;
      }
      await loadFile(next);
    });

    reloadDiskBtn.addEventListener("click", () => loadFile(currentFile, true));
    dismissDiskBtn.addEventListener("click", () => diskBanner.classList.remove("visible"));

    wrapBtn.addEventListener("click", () => {
      lineWrap = !lineWrap;
      editor.style.whiteSpace = lineWrap ? "pre-wrap" : "pre";
      wrapBtn.classList.toggle("active", lineWrap);
    });

    modeButtons.forEach((btn) => {
      btn.addEventListener("click", () => {
        const mode = btn.dataset.mode;
        workspace.className = "workspace mode-" + mode;
        modeButtons.forEach((b) => b.classList.toggle("active", b === btn));
      });
    });

    // Draggable split divider
    let dragging = false;
    divider.addEventListener("mousedown", (e) => {
      dragging = true;
      divider.classList.add("dragging");
      document.body.classList.add("dragging-split");
      e.preventDefault();
    });
    window.addEventListener("mousemove", (e) => {
      if (!dragging) return;
      const rect = workspace.getBoundingClientRect();
      const pct = Math.min(80, Math.max(20, ((e.clientX - rect.left) / rect.width) * 100));
      const widthStr = pct.toFixed(1) + "%";
      editorPane.style.width = widthStr;
      localStorage.setItem("resume_split_width", widthStr);
    });
    window.addEventListener("mouseup", () => {
      if (!dragging) return;
      dragging = false;
      divider.classList.remove("dragging");
      document.body.classList.remove("dragging-split");
    });

    closeErr.addEventListener("click", () => errorPanel.classList.remove("visible"));
    rebuildBtn.addEventListener("click", () => {
      fetch("/rebuild", { method: "POST" }).catch(() => {});
    });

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
      if (state.engine) parts.push(state.engine);
      if (state.duration !== null && state.duration !== undefined) {
        parts.push(state.duration.toFixed(2) + "s");
      }
      if (state.updated_at) parts.push(state.updated_at);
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

      // Sync editor if current file changed externally on disk
      const hashes = state.file_hashes || {};
      const diskHash = hashes[currentFile];
      if (diskHash && lastSavedHash && diskHash !== lastSavedHash) {
        if (!isDirty) {
          loadFile(currentFile, true);
        } else {
          diskBanner.classList.add("visible");
        }
      }
    }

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

    (async () => {
      await loadFileList();
      await loadFile(currentFile);
      connect();
    })();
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


def list_editable_files() -> List[str]:
    files: List[str] = []
    if not SRC_DIR.exists():
        return files
    for path in sorted(SRC_DIR.iterdir()):
        if path.is_file() and path.suffix.lower() in EDITABLE_EXTENSIONS:
            files.append(path.name)
    if MAIN_TEX in files:
        files.remove(MAIN_TEX)
        files.insert(0, MAIN_TEX)
    return files


def resolve_editable_file(name: str) -> Optional[Path]:
    if not name or "/" in name or "\\" in name or name in (".", ".."):
        return None
    candidate = (SRC_DIR / name).resolve()
    try:
        candidate.relative_to(SRC_DIR.resolve())
    except ValueError:
        return None
    if candidate.suffix.lower() not in EDITABLE_EXTENSIONS:
        return None
    if not candidate.is_file():
        return None
    return candidate


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def compute_editable_hashes() -> Dict[str, str]:
    hashes: Dict[str, str] = {}
    for name in list_editable_files():
        p = SRC_DIR / name
        try:
            hashes[name] = file_sha256(p)
        except OSError:
            continue
    return hashes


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
            "file_hashes": compute_editable_hashes(),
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

    def refresh_hashes(self) -> Dict[str, str]:
        hashes = compute_editable_hashes()
        self._update_state(file_hashes=hashes)
        return hashes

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
                self._update_state(status="building", file_hashes=compute_editable_hashes())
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
                        file_hashes=compute_editable_hashes(),
                    )
                else:
                    print(f"[build] Failed in {duration:.2f}s:\n{err}", flush=True)
                    self._update_state(
                        status="error",
                        has_pdf=OUTPUT_PDF.exists(),
                        duration=duration,
                        updated_at=ts,
                        error=err,
                        file_hashes=compute_editable_hashes(),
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
                self.refresh_hashes()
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

        def _send_json(self, obj: object, status: HTTPStatus = HTTPStatus.OK) -> None:
            data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self._send_bytes(data, "application/json; charset=utf-8", status)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path

            if path in ("/", "/index.html"):
                self._send_bytes(INDEX_HTML.encode("utf-8"), "text/html; charset=utf-8")
                return

            if path == "/resume.pdf":
                if not OUTPUT_PDF.exists():
                    msg = html.escape("PDF not built yet.").encode("utf-8")
                    self._send_bytes(msg, "text/plain; charset=utf-8", HTTPStatus.NOT_FOUND)
                    return
                self._send_bytes(OUTPUT_PDF.read_bytes(), "application/pdf")
                return

            if path == "/status":
                self._send_json(manager.get_state())
                return

            if path == "/api/files":
                self._send_json({"files": list_editable_files()})
                return

            if path == "/api/file":
                params = parse_qs(parsed.query)
                name = (params.get("name") or [MAIN_TEX])[0]
                target = resolve_editable_file(name)
                if not target:
                    self._send_json({"error": "Invalid or missing file"}, HTTPStatus.BAD_REQUEST)
                    return
                content = target.read_text(encoding="utf-8", errors="replace")
                self._send_json(
                    {
                        "name": target.name,
                        "content": content,
                        "sha256": file_sha256(target),
                    }
                )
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
            path = urlparse(self.path).path
            if path == "/rebuild":
                manager.trigger(force=True, reason="Manual rebuild requested")
                self._send_json({"ok": True})
                return
            self._send_bytes(b"Not Found", "text/plain; charset=utf-8", HTTPStatus.NOT_FOUND)

        def do_PUT(self) -> None:
            path = urlparse(self.path).path
            if path != "/api/file":
                self._send_bytes(b"Not Found", "text/plain; charset=utf-8", HTTPStatus.NOT_FOUND)
                return

            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._send_json({"error": "Invalid Content-Length"}, HTTPStatus.BAD_REQUEST)
                return

            if length <= 0 or length > 2 * 1024 * 1024:
                self._send_json({"error": "Payload size out of bounds"}, HTTPStatus.BAD_REQUEST)
                return

            try:
                raw = self.rfile.read(length)
                payload = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_json({"error": "Invalid JSON body"}, HTTPStatus.BAD_REQUEST)
                return

            name = payload.get("name")
            content = payload.get("content")
            if not isinstance(name, str) or not isinstance(content, str):
                self._send_json({"error": "Missing name or content"}, HTTPStatus.BAD_REQUEST)
                return

            target = resolve_editable_file(name)
            if not target:
                self._send_json({"error": "File not editable"}, HTTPStatus.BAD_REQUEST)
                return

            tmp = target.parent / f".{target.name}.tmp"
            tmp.write_text(content, encoding="utf-8")
            os.replace(tmp, target)

            digest = file_sha256(target)
            manager.refresh_hashes()
            manager.trigger(force=False, reason=f"Saved from web editor: {target.name}")
            self._send_json({"ok": True, "name": target.name, "sha256": digest})

    return PreviewHandler


def main() -> int:
    parser = argparse.ArgumentParser(description="Local split-pane LaTeX editor and live preview server")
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
    print(f"[dev] Studio:  http://{args.host}:{args.port}", flush=True)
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
