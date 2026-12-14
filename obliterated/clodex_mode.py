"""The v1 Clodex pipeline (plan → build → audit in a git worktree), kept as /clodex.

Clodex is optional: if it is not installed this mode reports that and the rest still works.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from . import config
from .bus import Bus
from .procs import Jobs


def available() -> bool:
    return config.enable_clodex()


def manager(project: Path):
    if not available():
        raise RuntimeError("Clodex kurulu değil. /clodex modu için Clodex gerekli; DUO modu Clodex'siz çalışır.")
    from clodex.tasks import TaskManager
    return TaskManager(project)


def show_artifacts(bus: Bus, folder: Path, seen: set, reviewers: list[dict]) -> None:
    files = [folder / "01-claude-plan.json", folder / "02-codex-implementation.md"]
    files += sorted([*folder.glob("audit-attempt-*.json"), *folder.glob("fix-attempt-*.md")],
                    key=lambda p: p.stat().st_mtime_ns)
    for path in files:
        if path in seen or not path.exists():
            continue
        raw = path.read_text(encoding="utf-8", errors="replace").strip()
        if not raw:
            continue
        try:
            if path.suffix == ".md":
                report = raw.split("stderr:\n", 1)[0].strip()
                topic = "düzeltme" if path.name.startswith("fix") else "uygulama raporu"
                bus.board("Codex", "Claude", topic, report or "Rapor metni alınamadı.")
            elif path.name.startswith("01"):
                plan = json.loads(raw)
                steps = [plan.get("goal", ""), *["• " + s for s in plan.get("implementation_spec", [])]]
                steps += ["Test  " + s for s in plan.get("test_commands", [])]
                bus.board("Claude", "Codex", "plan", "\n".join(steps))
            else:
                verdict = json.loads(raw)
                reviewer = verdict.get("reviewer_id")
                backend = next((r.get("backend") for r in reviewers if r.get("id") == reviewer), None)
                actor = {"claude": "Claude", "codex": "Codex"}.get(backend, "Sistem")
                detail = [verdict.get("summary", ""), *[str(i) for i in verdict.get("required_fixes", [])]]
                bus.board(actor, "Ekip", "inceleme • " + str(reviewer), "\n".join(detail))
            seen.add(path)
        except (ValueError, KeyError):  # file still being written
            continue


def watch(bus: Bus, jobs: Jobs, mgr, ident: str) -> str:
    seen: set = set()
    stage = None
    reviewers = mgr.config.reviewers
    while True:
        if jobs.stop.is_set():
            mgr.cancel(ident)
            bus.say("Sistem", "Durdurma isteği Clodex'e iletildi.")
            return "cancelled"
        found = mgr.get(ident)
        if not found:
            raise RuntimeError(f"Clodex çalışması bulunamadı: {ident}")
        run = found["run"]
        folder = Path(run["artifacts_dir"])
        show_artifacts(bus, folder, seen, reviewers)
        status = run["status"]
        from clodex.tasks import ACTIVE_STATUSES
        if status not in ACTIVE_STATUSES:
            if status == "approved":
                bus.say("Sistem", "Clodex incelemesi onaylandı. /fark ile incele, /uygula ile projeye al.")
            elif status == "applied":
                bus.say("Sistem", "Değişiklikler projeye alındı.")
            else:
                bus.say("Uyarı", run.get("error") or status, "Clodex")
            return status
        current = "Claude planlıyor"
        if (folder / "01-claude-plan.json").exists():
            current = "Codex uyguluyor"
        if (folder / "02-codex-implementation.md").exists():
            current = "İnceleme ve düzeltme"
        if current != stage:
            bus.phase(current)
            stage = current
        time.sleep(1)


def run(bus: Bus, jobs: Jobs, project: Path, task: str) -> str:
    mgr = manager(project)
    result = mgr.start(task, workspace_backend="git-worktree")
    if not result.run_id:
        raise RuntimeError(result.data.get("error") or "Clodex görevi başlatılamadı.")
    return watch(bus, jobs, mgr, result.run_id)


def latest(project: Path) -> dict | None:
    mgr = manager(project)
    runs = [r for r in mgr.state.list_runs() if r.get("artifacts_dir") and not r["id"].startswith("native-")]
    return runs[0] if runs else None


def apply(project: Path, run_id: str) -> str:
    from clodex.workflow import ClodexWorkflow
    result = ClodexWorkflow(project).apply_run(run_id)
    return "Değişiklikler uygulandı." if result.status == "applied" else str(result.data)
