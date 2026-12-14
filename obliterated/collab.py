"""Multi-agent collaboration: DUO (plan → split → build → cross-review → fix) and PARALLEL review.

Every step is visible: each agent streams into the feed and every hand-off between agents
is posted to the board (sender → recipient, topic, body) and saved in the store.
"""
from __future__ import annotations

import concurrent.futures as futures
import hashlib
import json
import os
import re
import secrets
import shutil
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import config, tools
from .bus import Bus
from .procs import git, git_run
from .store import Store
from .team import Team

OTHER = {"Claude": "Codex", "Codex": "Claude"}
MAX_DIFF = 50000
MAX_CHUNKS = 4  # review calls per reviewer per round


def extract_json(text: str) -> dict | None:
    """Return the first JSON object in a model reply (fenced or bare)."""
    for block in re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S):
        try:
            return json.loads(block)
        except ValueError:
            pass
    start = text.find("{")
    while start != -1:
        depth, in_str, escape = 0, False, False
        for index in range(start, len(text)):
            char = text[index]
            if in_str:
                if escape:
                    escape = False
                elif char == "\\":
                    escape = True
                elif char == '"':
                    in_str = False
            elif char == '"':
                in_str = True
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start:index + 1])
                    except ValueError:
                        break
        start = text.find("{", start + 1)
    return None


def as_list(value) -> list[str]:
    if not value:
        return []
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    return [str(v) for v in value] if isinstance(value, list) else [str(value)]


@dataclass
class Task:
    id: str
    owner: str
    title: str
    detail: str = ""
    files: list[str] = field(default_factory=list)


@dataclass
class Plan:
    goal: str
    tasks: list[Task]
    tests: list[str] = field(default_factory=list)
    notes: str = ""

    @classmethod
    def parse(cls, reply: str, fallback_goal: str) -> "Plan":
        data = extract_json(reply) or {}
        tasks = []
        for number, raw in enumerate(data.get("tasks") or [], 1):
            if not isinstance(raw, dict):
                continue
            owner = str(raw.get("owner", "Codex")).strip().title()
            tasks.append(Task(str(raw.get("id") or f"T{number}"), owner if owner in OTHER else "Codex",
                              str(raw.get("title") or raw.get("detail") or "Görev"), str(raw.get("detail") or ""),
                              as_list(raw.get("files"))))
        review = re.compile(r"incele|gözden geçir|review|denetle", re.I)
        building = [t for t in tasks if not (review.search(t.title) and not t.files)]
        tasks = building or tasks  # review happens in its own step; a review "task" would only cost a call
        if not tasks:  # the planner answered in prose: hand the whole plan to Codex as one task
            tasks = [Task("T1", "Codex", fallback_goal[:80], reply.strip()[:6000])]
        return cls(str(data.get("goal") or fallback_goal), tasks[:5], [str(t) for t in data.get("tests") or []],
                   str(data.get("notes") or ""))

    def summary(self) -> str:
        lines = [self.goal]
        lines += [f"{t.id} • {t.owner} • {t.title}" + (f"  [{', '.join(t.files)}]" if t.files else "") for t in self.tasks]
        lines += ["Test  " + t for t in self.tests]
        return "\n".join(lines)


PLAN_PROMPT = """You are the team's planner. Analyse the task and split it between Codex and Claude.
Rules:
- Cheapest path: few, clear tasks (at most 5). Most implementation goes to Codex.
- Give Claude only work it clearly does better: architecture, UI text, documentation.
- List the files each task touches in "files"; never give one file to two owners.
- Put the test commands to run in "tests": plain commands such as `python -m pytest -q` or `npm test`,
  with no pipes, chaining or redirection.
- Do not add review tasks: review is a separate automatic step.
- Write goal, titles and details in English.
{tools}Return exactly one JSON block in this shape:
```json
{{"goal": "...", "tasks": [{{"id": "T1", "owner": "Codex", "title": "...", "detail": "...", "files": ["..."]}}],
 "tests": ["..."], "notes": "..."}}
```
{context}The user's request (may be in Turkish): {task}"""

BUILD_PROMPT = """Team goal: {goal}
Your task ({id}): {title}
Details: {detail}
Files you own: {files}
Other tasks: {others}
{earlier}Work only inside this folder. When done, run these tests: {tests}
Finish with a short report in English: what changed, test results, remaining risks."""

NO_TESTS = "none (you cannot run commands; Codex runs the tests)"

FIX_PROMPT = """Goal: {goal}
{reviewer} reviewed your code and asked for fixes:
{issues}
Fix them, run the tests again ({tests}) and give a short report in English."""

REVIEW_PROMPT = """Team goal: {goal}
Plan:
{plan}
Implementer reports:
{reports}
Review the diff below. Report only real bugs, gaps and risks; no matters of taste.
Write "summary" and the issues in English for your teammates, and "summary_tr": one or two Turkish
sentences telling the user the outcome.
Return exactly one JSON block in this shape:
```json
{{"approved": true, "summary": "...", "summary_tr": "...",
 "issues": [{{"severity": "high|medium|low", "file": "...", "detail": "...", "owner": "Codex"}}]}}
```
Diff:
{diff}"""


@dataclass
class DuoResult:
    run_id: str
    status: str
    branch: str = ""
    worktree: str = ""
    diff_path: str = ""
    summary: str = ""


class Duo:
    def __init__(self, team: Team, bus: Bus, store: Store, project: Path, max_rounds: int = 2,
                 auto_apply: bool = False) -> None:
        self.team, self.bus, self.store, self.project = team, bus, store, project
        self.max_rounds = max_rounds
        self.auto_apply = auto_apply

    # ------------------------------------------------------------------ helpers
    def post(self, run: str, sender: str, to: str, topic: str, body: str) -> None:
        self.store.post(run, sender, to, topic, body)
        self.bus.board(sender, to, topic, body)

    def worktree(self, run_id: str) -> tuple[Path, str, str]:
        if not git(self.project, "rev-parse", "--verify", "HEAD", check=False).strip():
            raise RuntimeError("Projede hiç commit yok. Önce bir commit oluştur.")
        status = [line for line in git(self.project, "status", "--porcelain").splitlines() if line.strip()]
        changed = [line[3:] for line in status]
        if changed:
            untracked = all(line.startswith("??") for line in status)
            kind = "izlenmeyen dosyalar" if untracked else "commit'lenmemiş değişiklikler"
            names = ", ".join(changed[:5]) + (f" (+{len(changed) - 5})" if len(changed) > 5 else "")
            self.bus.say("Uyarı", f"Projede {kind} var: {names}\nEkip son commit üzerinden çalışır; bunları görmez. "
                         + ("Ekibin görmesi gerekiyorsa git add ile ekleyip /kaydet ile commit'le."
                            if untracked else "Gerekliyse /kaydet ile commit'le."), "DUO")
        base = git(self.project, "rev-parse", "HEAD").strip()
        path = worktree_root(self.project) / run_id
        path.parent.mkdir(parents=True, exist_ok=True)
        branch = f"obliterated/{run_id}"
        git(self.project, "worktree", "add", "-q", "-b", branch, str(path), "HEAD")
        return path, branch, base

    @staticmethod
    def snapshot(tree: Path, base: str) -> tuple[str, str]:
        """Stage everything and return (diff against the run's base, tree hash of that exact state).

        Diffing against `base` (not HEAD) includes commits an agent made itself."""
        git(tree, "add", "-A")
        return git(tree, "diff", "--cached", "--stat", "--patch", base), git(tree, "write-tree").strip()

    def tools_note(self) -> str:
        """Tell the planner which agent can reach which MCP server, so live-tool work goes to the right owner."""
        servers = {actor: list(self.team.mcp_for(actor)) for actor in OTHER}
        if not any(servers.values()):
            return ""
        have = "; ".join(f"{actor}: {', '.join(names) or 'none'}" for actor, names in servers.items())
        return (f"- MCP servers each agent can use: {have}. Give MCP work only to an agent that has the server.\n"
                "- MCP tools act outside this repository (for example live in Roblox Studio); those changes do not "
                "appear in the diff. Never create repository files just to produce a diff. If the request is "
                "entirely MCP work, use one task, or two at most (e.g. a dry run, then the change), for one owner.\n")

    def save(self, record: dict) -> None:
        self.store.put("last_duo", json.dumps(record, ensure_ascii=False))

    # ------------------------------------------------------------------ flow
    def run(self, task: str, context: str = "") -> DuoResult:
        run_id = "duo-" + time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)
        self.bus.phase("Çalışma kopyası hazırlanıyor")
        tree, branch, base = self.worktree(run_id)
        record = {"run": run_id, "branch": branch, "worktree": str(tree), "base": base, "status": "running", "task": task}
        self.save(record)
        self.post(run_id, "Sistem", "Ekip", "başlangıç", f"Ayrı Git çalışma kopyası: {tree}\nDal: {branch}")
        try:
            result = self._run(task, context, record, tree, branch, base)
        except BaseException as exc:
            record["status"] = "stopped" if exc.__class__.__name__ == "Stopped" else "failed"
            record["error"] = str(exc)[:500]
            self.save(record)
            self.post(run_id, "Sistem", "Ekip", record["status"],
                      f"Çalışma yarıda kaldı. Çalışma kopyası incelemen için bırakıldı: {tree}\nDal: {branch}")
            raise
        if result.status == "approved" and self.auto_apply:
            self.autoapply(result)
        return result

    def autoapply(self, result: DuoResult) -> None:
        """Transfer an approved run. Any failure leaves the run approved so /uygula can retry later."""
        try:
            self.team.jobs.check()
            if self.store.get("access") == "oku":
                self.bus.say("Uyarı", "Salt okunur moda geçildiği için otomatik aktarım yapılmadı.", "Otonom")
                return
            validation = (last_run(self.store) or {}).get("validation") or {}
            if validation and validation.get("state") != "passed":
                self.bus.say("Uyarı", "Testler doğrulanamadığı için otomatik aktarım yapılmadı. /fark ile bak, "
                             "/uygula ile aktar.", "Otonom")
                return
            self.bus.say("Sistem", apply_last(self.store, self.project), "Otonom")
            result.status = "applied"
        except Exception as exc:
            name = "durduruldu" if exc.__class__.__name__ == "Stopped" else str(exc)
            self.bus.say("Uyarı", f"Otomatik aktarım yapılmadı: {name}\nÇalışma onaylı duruyor; /uygula ile tekrar dene.",
                         "Otonom")

    def _run(self, task: str, context: str, record: dict, tree: Path, branch: str, base: str) -> DuoResult:
        jobs = self.team.jobs
        run_id = record["run"]
        # 1. Plan
        self.bus.phase("Claude planlıyor")
        prompt = PLAN_PROMPT.format(task=task, context=("Context:\n" + context + "\n\n") if context else "",
                                    tools=self.tools_note())
        plan = Plan.parse(self.team.ask("Claude", prompt, readonly=True, cwd=tree, label="Plan", audience="team").text,
                          task)
        self.post(run_id, "Claude", "Codex", "plan", plan.summary())
        record["goal"] = plan.goal
        self.save(record)
        jobs.check()

        # 2. Build (owners in parallel when their files do not overlap)
        reports = self.build(run_id, plan, tree)
        local_tests = self.store.flag("run_tests")  # Obliterated runs allow-listed tests itself, no model call
        needs_verify = local_tests or any(t.owner == "Claude" for t in plan.tasks)  # Claude has no shell
        jobs.check()

        # 3. Review / fix loop. Approval is bound to the exact tree that was reviewed.
        verdict: dict = {}
        reviewed = ""
        for round_no in range(1, self.max_rounds + 2):
            diff, reviewed = self.snapshot(tree, base)
            if not diff.strip():
                self.post(run_id, "Sistem", "Ekip", "sonuç", "Hiç dosya değişmedi.")
                record["status"] = "empty"
                break
            failed = False
            if plan.tests and needs_verify:
                # Claude has no shell: Codex runs the planned tests on the final state before the review.
                state, report = self.verify(run_id, plan, tree)
                diff, tested = self.snapshot(tree, base)
                if tested != reviewed:
                    state, report = "unverified", report + "\nTest sırasında dosyalar değişti; son hal doğrulanmadı."
                reviewed = tested
                reports = {**reports, "Test": report}
                record["validation"] = {"state": state, "tree": reviewed}
                failed = state == "failed"
                needs_verify = failed or local_tests  # after a failure the fixed state must be tested again
            verdict = self.review(run_id, plan, reports, diff, tree)
            if failed:  # a test that ran and failed blocks; one that could not run only warns (see autoapply)
                verdict["approved"] = False
                verdict["issues"].append({"severity": "high", "file": "", "owner": "Codex",
                                          "detail": "Planned tests failed:\n" + reports["Test"]})
                self.post(run_id, "Sistem", "Ekip", "test engeli", "Testler başarısız; onay verilmedi.")
            jobs.check()
            if verdict["approved"]:
                record["status"] = "approved"
                break
            if round_no > self.max_rounds or verdict.get("too_large"):
                record["status"] = "needs-attention"
                break
            reports = self.fix(run_id, plan, verdict, tree, round_no)
            needs_verify = needs_verify or "Claude" in reports
            jobs.check()

        # 4. Commit the reviewed state on the run branch and save the diff
        result = DuoResult(run_id, record["status"], branch, str(tree),
                           summary=verdict.get("summary_tr") or verdict.get("summary", ""))
        if record["status"] in ("approved", "needs-attention"):
            git(tree, "add", "-A")
            if git(tree, "write-tree").strip() != reviewed:
                raise RuntimeError("Çalışma kopyası incelemeden sonra değişti; onay geçersiz.")
            git(tree, "-c", "user.name=Obliterated", "-c", "user.email=obliterated@localhost",
                "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "--allow-empty",
                "-m", f"Obliterated DUO: {plan.goal[:60]}", "-m", plan.summary())
            record["tree"] = reviewed
            record["commit"] = git(tree, "rev-parse", "HEAD").strip()
            patch = git(tree, "diff", f"{base}..HEAD")
            runs = config.DATA / "runs"
            runs.mkdir(parents=True, exist_ok=True)
            path = runs / f"{run_id}.diff"
            path.write_text(patch, encoding="utf-8")
            result.diff_path = record["diff"] = str(path)
        self.save(record)
        return result

    def verify(self, run_id: str, plan: Plan, tree: Path) -> tuple[str, str]:
        """Returns ("passed" | "failed" | "unverified", report)."""
        if self.store.flag("run_tests"):
            refused = [c for c in plan.tests if not tools.test_command(c)]
            if not refused:
                self.bus.phase("Obliterated testleri çalıştırıyor")
                state, report = tools.run_tests(self.team.jobs, tree, plan.tests)
                report = f"Yerel test sonucu ({state}):\n{report}"
                self.post(run_id, "Sistem", "Ekip", "test sonucu", report[:4000])
                return state, report[:3000]
            self.post(run_id, "Sistem", "Codex", "test izni",
                      "İzin listesinde olmayan test komutu, Codex'e bırakıldı:\n" + "\n".join(refused))
        self.bus.phase("Codex testleri çalıştırıyor")
        self.post(run_id, "Sistem", "Codex", "test isteği", "Tüm düzenlemeler bitti. Son hal üzerinde testleri çalıştır:\n" +
                  "\n".join(plan.tests))
        prompt = ("Do not change files. Only run these test commands in this folder and report each result, in "
                  "order, in one JSON block. Copy each command exactly; if it could not run, use exit_code null. "
                  'Shape: {"tests": [{"command": "cmd", "exit_code": 0, "summary": "result"}]}\n' +
                  "\n".join(plan.tests))
        report = self.team.ask("Codex", prompt, cwd=tree, label="Test", audience="team").text
        data = extract_json(report)
        results = data.get("tests") if isinstance(data, dict) else None
        codes = [r.get("exit_code") for r in results if isinstance(r, dict)] if isinstance(results, list) else []
        if any(type(code) is int and code != 0 for code in codes):
            state = "failed"
        elif len(codes) == len(plan.tests) and all(type(code) is int for code in codes):
            state = "passed"
        else:  # e.g. the Windows sandbox could not start the interpreter
            state = "unverified"
        report = f"Codex test sonucu ({state}): " + report[:3000]
        self.post(run_id, "Codex", "Ekip", "test sonucu", report)
        return state, report

    def build(self, run_id: str, plan: Plan, tree: Path) -> dict[str, str]:
        queues: dict[str, list[Task]] = {}
        for task in plan.tasks:
            queues.setdefault(task.owner, []).append(task)
        files = {owner: {f.lower() for t in tasks for f in t.files} for owner, tasks in queues.items()}
        concurrent = (len(queues) == 2 and all(files.values())
                      and not set.intersection(*files.values()))
        tests = ", ".join(plan.tests) or "projede uygun test varsa"

        finished: dict[str, str] = {}  # reports of finished tasks, visible to the tasks that run after them

        def work(owner: str) -> dict[str, str]:
            done = {}
            for task in queues[owner]:
                self.team.jobs.check()
                others = "; ".join(f"{t.id} {t.owner}: {t.title}" for t in plan.tasks if t is not task) or "yok"
                self.post(run_id, "Claude", owner, f"görev {task.id}", f"{task.title}\n{task.detail}".strip())
                prompt = BUILD_PROMPT.format(goal=plan.goal, id=task.id, title=task.title, detail=task.detail or "-",
                                             files=", ".join(task.files) or "gerektiği kadar", others=others,
                                             earlier=("Reports of finished tasks:\n" + "\n".join(
                                                 v[:1500] for v in list(finished.values())) + "\n") if finished else "",
                                             tests=tests if owner == "Codex" else NO_TESTS)
                report = self.team.ask(owner, prompt, cwd=tree, label=f"Uygulama {task.id}", audience="team").text
                self.post(run_id, owner, OTHER[owner], f"rapor {task.id}", report[:4000])
                done[task.id] = finished[task.id] = f"{owner} ({task.id}): {report[:3000]}"
            return done

        if concurrent:
            self.bus.phase("Claude ve Codex aynı anda uyguluyor")
            reports: dict[str, str] = {}
            with futures.ThreadPoolExecutor(max_workers=2) as pool:
                for done in pool.map(work, list(queues)):
                    reports.update(done)
            return reports
        reports = {}
        for owner in queues:
            self.bus.phase(f"{owner} uyguluyor")
            reports.update(work(owner))
        return reports

    def review(self, run_id: str, plan: Plan, reports: dict[str, str], diff: str, tree: Path) -> dict:
        authors = {t.owner for t in plan.tasks}
        reviewers = [OTHER[a] for a in sorted(authors)]  # each author is reviewed by the other agent
        chunks = split_diff(diff, MAX_DIFF)  # every hunk is shown to the reviewer; nothing is cut off
        if len(chunks) > MAX_CHUNKS:  # too big to review at a sane cost: fail closed instead of paying for it
            summary = (f"Diff çok büyük ({len(diff):,} karakter, {len(chunks)} parça). Otomatik inceleme yapılmadı; "
                       "/fark ile kendin incele.")
            self.post(run_id, "Sistem", "Ekip", "inceleme atlandı", summary)
            return {"approved": False, "too_large": True, "summary": summary, "issues": []}
        verdicts = []
        for reviewer in reviewers:
            for number, chunk in enumerate(chunks, 1):
                self.bus.phase(f"{reviewer} inceliyor" + (f" • parça {number}/{len(chunks)}" if len(chunks) > 1 else ""))
                part = f"(Diff parça {number}/{len(chunks)}; diğer parçalar ayrıca incelenecek.)\n" if len(chunks) > 1 else ""
                prompt = REVIEW_PROMPT.format(goal=plan.goal, plan=plan.summary(),
                                              reports="\n\n".join(reports.values()), diff=part + chunk)
                text = self.team.ask(reviewer, prompt, readonly=True, cwd=tree, label="İnceleme", audience="team").text
                verdict = normalize_verdict(extract_json(text), text, OTHER[reviewer])
                body = verdict["summary"] + "".join(
                    f"\n• [{i['severity']}] {i.get('file', '')} {i['detail']}" for i in verdict["issues"])
                self.post(run_id, reviewer, OTHER[reviewer], "onay" if verdict["approved"] else "düzeltme isteği",
                          body.strip())
                verdicts.append(verdict)
        return {"approved": all(v["approved"] for v in verdicts),
                "summary": " | ".join(v["summary"] for v in verdicts if v["summary"]),
                "summary_tr": " ".join(v.get("summary_tr", "") for v in verdicts if v.get("summary_tr")),
                "issues": [i for v in verdicts for i in v["issues"]]}

    def fix(self, run_id: str, plan: Plan, verdict: dict, tree: Path, round_no: int) -> dict[str, str]:
        by_owner: dict[str, list[dict]] = {}
        for issue in verdict.get("issues") or []:
            if issue["severity"] in NON_BLOCKING:
                continue
            by_owner.setdefault(issue["owner"], []).append(issue)
        if not by_owner:  # rejected without a concrete blocking issue: send the summary to the main implementer
            owner = max(OTHER, key=lambda o: sum(t.owner == o for t in plan.tasks))
            by_owner[owner] = [{"severity": "medium", "file": "", "detail": verdict.get("summary") or "İnceleme onay vermedi."}]
        reports = {}
        for owner, issues in by_owner.items():
            self.bus.phase(f"{owner} düzeltiyor • tur {round_no}")
            text = "\n".join(f"- [{i['severity']}] {i.get('file', '')}: {i['detail']}" for i in issues)
            prompt = FIX_PROMPT.format(goal=plan.goal, reviewer=OTHER[owner], issues=text,
                                       tests=(", ".join(plan.tests) or "the relevant tests") if owner == "Codex" else NO_TESTS)
            report = self.team.ask(owner, prompt, cwd=tree, label=f"Düzeltme • tur {round_no}", audience="team").text
            self.post(run_id, owner, OTHER[owner], f"düzeltme raporu {round_no}", report[:4000])
            reports[owner] = f"{owner} düzeltme: {report[:3000]}"
        return reports


NON_BLOCKING = ("low", "info")


def normalize_verdict(data, text: str, default_owner: str) -> dict:
    """Validate a reviewer verdict. Fails closed: only a JSON boolean `true` with no blocking issue approves.

    Unknown severities (e.g. "critical") block; issues given as strings become medium issues."""
    if not isinstance(data, dict):
        return {"approved": False, "summary": text[:1500].strip() or "İnceleme yanıtı okunamadı.",
                "issues": [{"severity": "medium", "file": "", "detail": "Geçerli JSON karar yok: " + text[:1200],
                            "owner": default_owner}]}
    raw = data.get("issues")
    raw = raw if isinstance(raw, list) else ([raw] if raw else [])
    issues = []
    for item in raw:
        if not isinstance(item, dict):
            item = {"detail": str(item)}
        owner = str(item.get("owner") or default_owner).strip().title()
        issues.append({"severity": str(item.get("severity") or "medium").strip().lower(),
                       "file": str(item.get("file") or ""), "detail": str(item.get("detail") or item.get("message") or ""),
                       "owner": owner if owner in OTHER else default_owner})
    blocking = [i for i in issues if i["severity"] not in NON_BLOCKING]
    return {"approved": data.get("approved") is True and not blocking,
            "summary": str(data.get("summary") or "")[:2000], "summary_tr": str(data.get("summary_tr") or "")[:600],
            "issues": issues}


def split_diff(diff: str, limit: int) -> list[str]:
    """Split a diff into chunks below `limit`, on file boundaries when possible; never drops content."""
    if len(diff) <= limit:
        return [diff]
    files = re.split(r"(?m)^(?=diff --git )", diff)
    chunks: list[str] = []
    current = ""
    for part in files:
        while len(part) > limit:  # a single huge file: hard split
            if current:
                chunks.append(current)
                current = ""
            chunks.append(part[:limit])
            part = part[limit:]
        if len(current) + len(part) > limit and current:
            chunks.append(current)
            current = ""
        current += part
    if current:
        chunks.append(current)
    return chunks


def worktree_root(project: Path) -> Path:
    return config.WORKTREES / hashlib.sha1(str(project).lower().encode()).hexdigest()[:10]


def identity(project: Path) -> list[str]:
    """A commit needs an identity; many machines have none configured."""
    if git(project, "config", "user.email", check=False).strip():
        return []
    return ["-c", "user.name=Obliterated", "-c", "user.email=obliterated@localhost"]


def commit_project(project: Path, message: str) -> str:
    """Commit what is staged (or, with nothing staged, the tracked changes). Never adds untracked files."""
    if not git(project, "diff", "--cached", "--name-only").strip():
        git(project, "add", "-u")
    staged = git(project, "diff", "--cached", "--stat")
    if not staged.strip():
        raise RuntimeError("Commit'lenecek değişiklik yok. (Yeni dosyalar için önce git add.)")
    result = git_run(project, *identity(project), "commit", "-q", "-m", message)
    if result.returncode:
        raise RuntimeError("Commit başarısız:\n" + (result.stdout + result.stderr)[-1500:])
    return f"Commit'lendi • {git(project, 'rev-parse', '--short', 'HEAD').strip()}  {message}\n{staged}"


def default_message(store: Store) -> str:
    record = last_run(store) or {}
    goal = record.get("goal") if record.get("status") == "applied" else ""
    return "Obliterated: " + (goal or "kayıt")[:72]


def cleanup(store: Store, project: Path) -> str:
    """Remove leftover DUO worktrees and branches. Keeps the last run while it can still be applied."""
    record = last_run(store) or {}
    pending = record.get("status") in ("approved", "needs-attention")
    keep_tree = os.path.normcase(str(Path(record["worktree"]).resolve())) if pending and record.get("worktree") else ""
    keep_branch = record.get("branch", "") if pending else ""
    root = worktree_root(project).resolve()
    trees = 0
    for line in git(project, "worktree", "list", "--porcelain").splitlines():
        if not line.startswith("worktree "):
            continue
        path = Path(line[9:]).resolve()
        if path.is_relative_to(root) and os.path.normcase(str(path)) != keep_tree:
            git(project, "worktree", "remove", "--force", str(path), check=False)
            trees += 1
    git(project, "worktree", "prune", check=False)
    if root.exists():  # folders git no longer knows about
        for folder in root.iterdir():
            if folder.is_dir() and os.path.normcase(str(folder.resolve())) != keep_tree:
                shutil.rmtree(folder, ignore_errors=True)
    current = git(project, "branch", "--show-current", check=False).strip()
    branches = 0
    for branch in git(project, "for-each-ref", "--format=%(refname:short)", "refs/heads/obliterated/").split():
        if branch not in (keep_branch, current) and not git_run(project, "branch", "-D", branch).returncode:
            branches += 1
    kept = f"\nUygulanmayı bekleyen son çalışma korundu: {keep_branch}" if keep_branch else ""
    return f"Temizlendi • {trees} çalışma kopyası, {branches} dal.{kept}"


def last_run(store: Store) -> dict | None:
    raw = store.get("last_duo")
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def apply_last(store: Store, project: Path) -> str:
    """Squash-merge the reviewed run branch into the user's checkout. Never reports success it did not get."""
    record = last_run(store)
    if not record:
        raise RuntimeError("Uygulanacak DUO çalışması yok.")
    if record.get("status") not in ("approved", "needs-attention"):
        raise RuntimeError(f"Son DUO çalışması uygulanamaz: {record.get('status')}.")
    branch = record["branch"]
    if git(project, "status", "--porcelain", "--untracked-files=no").strip():
        raise RuntimeError("Projede commit'lenmemiş veya hazırlanmış değişiklikler var. Önce commit'le ya da stash'le, "
                           "sonra /uygula.")
    commit = record.get("commit") or git(project, "rev-parse", branch).strip()
    if git(project, "rev-parse", branch, check=False).strip() != commit or (
            record.get("tree") and git(project, "rev-parse", f"{commit}^{{tree}}").strip() != record["tree"]):
        raise RuntimeError(f"{branch} dalı incelenen halinden farklı. Güvenlik için aktarılmadı.")
    incoming = [p for p in git(project, "diff", "--name-only", "--no-renames", "-z", "HEAD", commit).split("\0") if p]
    tracked = {p for p in git(project, "ls-files", "-z").split("\0") if p}
    if sys.platform == "win32" or sys.platform == "darwin":  # case-insensitive: README.md == readme.md
        tracked = {p.lower() for p in tracked}
        occupied = [p for p in incoming if p.lower() not in tracked and (project / p).exists()]
    else:
        occupied = [p for p in incoming if p not in tracked and (project / p).exists()]
    if occupied:  # untracked or ignored local files (configs, secrets) would be overwritten
        raise RuntimeError("Aktarım projedeki izlenmeyen/yoksayılan dosyaların üzerine yazacaktı:\n" + "\n".join(occupied[:20]))
    # Merge the exact reviewed commit. A squash creates no commit, but conflict handling needs an identity,
    # and many machines have none configured.
    merge = git_run(project, "-c", "user.name=Obliterated", "-c", "user.email=obliterated@localhost",
                    "merge", "--squash", "--no-overwrite-ignore", commit)
    if merge.returncode:
        conflicted = git(project, "diff", "--name-only", "--diff-filter=U").strip()
        detail = (merge.stdout + merge.stderr)[-1500:]
        if conflicted:
            raise RuntimeError("Birleştirmede çakışma var. Çakışan dosyalar:\n" + conflicted +
                               "\nDüzeltip commit'le ya da `git reset --merge` ile geri al.\n" + detail)
        raise RuntimeError("Birleştirme başarısız, projede değişiklik yapılmadı.\n" + detail)
    staged = git(project, "diff", "--cached", "--stat")
    if not staged.strip():
        raise RuntimeError("Aktarılacak değişiklik bulunamadı.")
    tree = Path(record["worktree"])
    if tree.exists():
        git(project, "worktree", "remove", "--force", str(tree), check=False)
    record["status"] = "applied"
    store.put("last_duo", json.dumps(record, ensure_ascii=False))
    if store.flag("autocommit"):
        try:
            return "Değişiklikler projeye aktarıldı.\n" + commit_project(project, default_message(store))
        except RuntimeError as exc:
            return f"Değişiklikler aktarıldı ama otomatik commit yapılamadı: {exc}\n/kaydet ile tekrar dene.\n{staged}"
    return (f"Değişiklikler projeye aktarıldı ve hazırlandı (commit'lenmedi). /kaydet ile commit'le; sonraki DUO "
            f"son commit'ten başlar.\nDal korunuyor: {branch}\n{staged}")


PARALLEL_ROLES = {"Claude": "Review requirements, user experience, architecture and edge cases.",
                  "Codex": "Review the implementation, likely bugs and test coverage."}


def parallel(team: Team, bus: Bus, store: Store, task: str) -> dict[str, str]:
    """Both agents review at the same time, then each answers the other's report."""
    run_id = "par-" + time.strftime("%Y%m%d-%H%M%S")
    reports: dict[str, str] = {}
    with futures.ThreadPoolExecutor(max_workers=2) as pool:
        for turn in range(2):
            pending = {}
            for actor, role in PARALLEL_ROLES.items():
                other = OTHER[actor]
                instruction = role if not turn else (
                    f"Your first review:\n{reports[actor]}\n\n{other}'s report:\n{reports[other]}\n\n"
                    "Assess the other report with evidence. State where you agree and disagree. End with a section "
                    "'Türkçe özet:' of two or three Turkish sentences for the user.")
                prompt = f"Review only, do not change files. Be brief.\nUser request (may be in Turkish):\n{task}\n\n{instruction}"
                label = "Karşı değerlendirme" if turn else "İlk inceleme"
                pending[pool.submit(team.ask, actor, prompt, readonly=True, label=label, audience="team")] = actor
            bus.phase("Claude ve Codex aynı anda inceliyor" if not turn else "Raporlar karşılıklı iletildi")
            for job in futures.as_completed(pending):
                actor = pending[job]
                try:
                    reports[actor] = job.result().text
                    if not turn:
                        store.post(run_id, actor, OTHER[actor], "ilk rapor", reports[actor][:4000])
                        bus.board(actor, OTHER[actor], "ilk rapor", reports[actor][:600])
                except Exception as error:
                    bus.say("Uyarı", str(error), actor)
            if len(reports) < 2:
                bus.say("Sistem", "İki yanıt da gerekli olduğu için karşı değerlendirme yapılamadı.")
                break
    return reports
