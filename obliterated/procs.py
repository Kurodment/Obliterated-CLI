"""Child processes with line streaming and tree-kill cancellation."""
from __future__ import annotations

import subprocess
import sys
import threading
from collections import deque
from pathlib import Path
from typing import Callable, Iterator

from . import config

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class Stopped(RuntimeError):
    def __init__(self) -> None:
        super().__init__("Durduruldu.")


class Jobs:
    """Tracks running child processes so the user can stop all of them, or one actor's."""

    def __init__(self) -> None:
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.running: dict[str, list[subprocess.Popen]] = {}
        self.cancelled: set[str] = set()

    def reset(self) -> None:
        with self.lock:
            self.stop.clear()
            self.cancelled.clear()

    def check(self, actor: str | None = None) -> None:
        if self.stop.is_set() or (actor and actor in self.cancelled):
            raise Stopped()

    def cancel(self, actor: str | None = None) -> None:
        with self.lock:
            if actor is None:
                self.stop.set()
            else:
                self.cancelled.add(actor)
            targets = [p for name, procs in self.running.items() if actor is None or name == actor for p in procs]
        for proc in targets:
            kill_tree(proc)

    def stream(self, actor: str, args: list, text: str = "", cwd: Path | None = None,
               on_stderr: Callable[[str], None] | None = None, outcome: dict | None = None) -> Iterator[str]:
        """Yield stdout lines as they arrive. Raises Stopped when cancelled.

        When the generator is exhausted, `outcome` gets "code" and "stderr" (its tail)."""
        self.check(actor)
        proc = subprocess.Popen([str(a) for a in args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, encoding="utf-8", errors="replace", cwd=cwd,
                                env=config.child_env(), creationflags=NO_WINDOW, bufsize=1)
        with self.lock:
            self.running.setdefault(actor, []).append(proc)
        errors: deque[str] = deque(maxlen=200)  # only the tail is ever used

        def drain() -> None:
            for line in proc.stderr:
                errors.append(line)
                if on_stderr:
                    on_stderr(line)
        reader = threading.Thread(target=drain, daemon=True)
        reader.start()
        try:
            try:
                if text:
                    proc.stdin.write(text)
                proc.stdin.close()
            except OSError:
                pass
            for line in proc.stdout:
                self.check(actor)
                yield line.rstrip("\r\n")
            proc.wait()
            reader.join(timeout=2)
            self.check(actor)
            if outcome is not None:
                outcome.update(code=proc.returncode, stderr="".join(errors)[-1500:])
        finally:
            if proc.poll() is None:
                kill_tree(proc)
            with self.lock:
                procs = self.running.get(actor, [])
                if proc in procs:
                    procs.remove(proc)

    def run(self, actor: str, args: list, text: str = "", cwd: Path | None = None,
            keep: int = 2000) -> subprocess.CompletedProcess:
        """Run to completion keeping only the last `keep` stdout lines."""
        outcome: dict = {}
        lines = deque(self.stream(actor, args, text, cwd, outcome=outcome), maxlen=keep)
        return subprocess.CompletedProcess(args, outcome.get("code", 1), "\n".join(lines), outcome.get("stderr", ""))


def kill_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, creationflags=NO_WINDOW)
    else:
        proc.kill()


def git_run(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", creationflags=NO_WINDOW)


def git(cwd: Path, *args: str, check: bool = True, both: bool = False) -> str:
    """Run git. Returns stdout (stdout+stderr when `both`)."""
    result = git_run(cwd, *args)
    if check and result.returncode:
        raise RuntimeError(f"git {' '.join(args)}: {(result.stderr or result.stdout).strip()}")
    return result.stdout + result.stderr if both else result.stdout
