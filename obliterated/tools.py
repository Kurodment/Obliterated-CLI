"""Local tools the user runs directly: read a file, git status, PowerShell."""
from __future__ import annotations

import sys
import re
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


# ---------------------------------------------------------------------- test runner
# Only well-known test runners, run without a shell. The planner (a model) chooses the commands, so anything
# that could chain or redirect is refused and handed back to Codex's sandbox instead.
TEST_PREFIXES = (
    ("pytest",), ("python", "-m", "pytest"), ("py", "-m", "pytest"), ("python3", "-m", "pytest"),
    ("python", "-m", "unittest"), ("py", "-m", "unittest"), ("npm", "test"), ("npm", "run", "test"),
    ("pnpm", "test"), ("yarn", "test"), ("bun", "test"), ("deno", "test"), ("node", "--test"),
    ("npx", "vitest"), ("npx", "jest"), ("cargo", "test"), ("go", "test"), ("dotnet", "test"),
    ("mvn", "test"), ("gradle", "test"), ("ctest",),
)
UNSAFE = set(";&|<>$`%^!\n\r") | {"(", ")"}
TEST_TIMEOUT = 300


def test_command(command: str) -> list[str] | None:
    """The argument list for an allow-listed test command, or None."""
    if not command.strip() or UNSAFE & set(command):
        return None
    import shlex
    try:  # posix=False: Windows paths keep their backslashes
        args = [a[1:-1] if len(a) > 1 and a[0] == a[-1] and a[0] in "\"'" else a
                for a in shlex.split(command, posix=False)]
    except ValueError:
        return None
    for arg in args:  # stay inside the work folder
        if ".." in arg.replace("\\", "/").split("/") or Path(arg).is_absolute() or re.match(r"^[A-Za-z]:", arg):
            return None
    head = [Path(args[0]).name.lower().removesuffix(".exe").removesuffix(".cmd")] + args[1:] if args else []
    for prefix in TEST_PREFIXES:
        if tuple(head[:len(prefix)]) == prefix:
            return head
    return None


def run_tests(jobs: Jobs, cwd: Path, commands: list[str], timeout: int = TEST_TIMEOUT) -> tuple[str, str]:
    """Run allow-listed test commands in `cwd`. Returns ("passed" | "failed" | "unverified", report)."""
    import shutil
    import threading
    from .procs import Stopped
    lines, state = [], "passed"
    for command in commands:
        args = test_command(command)
        exe = shutil.which(args[0]) if args else None
        if not exe:
            lines.append(f"$ {command}\n  çalıştırılamadı ({'izin listesinde değil' if not args else 'bulunamadı'})")
            state = "failed" if state == "failed" else "unverified"
            continue
        fired = threading.Event()
        timer = threading.Timer(timeout, lambda: (fired.set(), jobs.cancel("Test")))
        timer.start()
        try:
            result = jobs.run("Test", [exe, *args[1:]], cwd=cwd, keep=200)
            code, output = result.returncode, (result.stdout + "\n" + result.stderr).strip()
        except Stopped:
            if not fired.is_set() or jobs.stop.is_set():
                raise  # the user pressed stop
            code, output = None, f"{timeout} saniyede bitmedi, durduruldu."
        finally:
            timer.cancel()
            with jobs.lock:
                jobs.cancelled.discard("Test")
        lines.append(f"$ {command}\n  çıkış {code}\n" + "\n".join("  " + l for l in output.splitlines()[-25:]))
        if code != 0:
            state = "failed"
    return state, "\n".join(lines)
