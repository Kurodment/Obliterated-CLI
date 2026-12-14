"""Local tools the user runs directly: read a file, git status, PowerShell."""
from __future__ import annotations

import sys
from pathlib import Path

from .procs import Jobs

LIMIT = 24000


def read_file(project: Path, name: str) -> str:
    path = (project / name.strip().strip('"')).resolve()
    if not path.is_relative_to(project.resolve()) or not path.is_file():
        raise ValueError("Proje içindeki bir metin dosyasını yaz: /oku klasör/dosya.py")
    with path.open(encoding="utf-8-sig", errors="replace") as handle:
        return handle.read(LIMIT)


def git_status(jobs: Jobs, project: Path) -> str:
    result = jobs.run("Terminal", ["git", "status", "--short", "--branch"], cwd=project)
    return (result.stdout + result.stderr)[:LIMIT] or f"Çıkış kodu {result.returncode}"


def shell(jobs: Jobs, project: Path, command: str) -> str:
    if sys.platform == "win32":
        args = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); " + command]
    else:
        args = ["sh", "-c", command]
    result = jobs.run("Terminal", args, cwd=project)
    return (result.stdout + ("\n" + result.stderr if result.stderr else ""))[:LIMIT].strip() or f"Çıkış kodu {result.returncode}"
