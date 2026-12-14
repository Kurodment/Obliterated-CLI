"""Paths, executable discovery and process environment."""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

LOCALAPPDATA = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
DATA = Path(os.environ.get("OBLITERATED_DATA", LOCALAPPDATA / "Obliterated")).resolve()  # long path, no 8.3 names
DEMO = Path(os.environ.get("OBLITERATED_DEMO", DATA / "Demo")).resolve()
WORKTREES = DATA / "worktrees"

# Variables set by host apps (Codex desktop, Claude Code) that must not leak into child agents.
HOST_VARIABLES = (
    "CODEX_APP_RUNTIME_CLI_PATH", "CODEX_CLI_PATH", "CODEX_WINDOWS_REGISTERED_CORE",
    "CODEX_WINDOWS_SANDBOX_PACKAGE_FAMILY", "CODEX_APP_TOOLS_PIPE_PATH",
    "CODEX_TASK_WORKSPACE_VERIFYING_IDENTITY", "CLAUDECODE", "CLAUDE_PROJECT_DIR",
    "CLAUDE_CODE_ENTRYPOINT",
)

# The standalone Codex CLI that was installed next to the old Clodex bridge; PATH is checked first.
CODEX_VENDOR = LOCALAPPDATA / "Programs/Clodex/codex-cli/node_modules/@openai/codex-win32-x64/vendor/x86_64-pc-windows-msvc/bin"


def find_claude() -> Path | None:
    found = shutil.which("claude.exe") or shutil.which("claude")
    if found:
        return Path(found)
    fallback = Path.home() / ".local/bin/claude.exe"
    return fallback if fallback.exists() else None


def find_codex() -> Path | None:
    configured = os.environ.get("OBLITERATED_CODEX")
    if configured and Path(configured).exists():
        return Path(configured)
    found = shutil.which("codex.exe") or shutil.which("codex")
    if found:
        return Path(found)
    vendor = CODEX_VENDOR / "codex.exe"
    return vendor if vendor.exists() else None


def find_ollama() -> Path | None:
    found = shutil.which("ollama.exe") or shutil.which("ollama")
    if found:
        return Path(found)
    fallback = LOCALAPPDATA / "Programs/Ollama/ollama.exe"
    return fallback if fallback.exists() else None


def child_env() -> dict[str, str]:
    env = os.environ.copy()
    for name in HOST_VARIABLES:
        env.pop(name, None)
    extra = [str(p.parent) for p in (find_codex(), find_claude()) if p]
    env["PATH"] = os.pathsep.join([*extra, env.get("PATH", "")])
    env["PYTHONUTF8"] = "1"
    return env


def ensure_data() -> None:
    DATA.mkdir(parents=True, exist_ok=True)
