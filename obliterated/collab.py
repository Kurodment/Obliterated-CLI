"""Multi-agent collaboration: DUO (plan → split → build → cross-review → fix) and PARALLEL review.

Every step is visible: each agent streams into the feed and every hand-off between agents
is posted to the board (sender → recipient, topic, body) and saved in the store.
"""
from __future__ import annotations

import concurrent.futures as futures
import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import config
from .bus import Bus
from .procs import git
from .store import Store
from .team import Team

OTHER = {"Claude": "Codex", "Codex": "Claude"}
MAX_DIFF = 60000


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
                              [str(f) for f in raw.get("files") or []]))
        review = re.compile(r"incele|gözden geçir|review|denetle", re.I)
        building = [t for t in tasks if not (review.search(t.title) and not t.files)]
        tasks = building or tasks  # review happens in its own step; a review "task" would only cost a call
        if not tasks:  # the planner answered in prose: hand the whole plan to Codex as one task
            tasks = [Task("T1", "Codex", fallback_goal[:80], reply.strip()[:6000])]
        return cls(str(data.get("goal") or fallback_goal), tasks[:6], [str(t) for t in data.get("tests") or []],
                   str(data.get("notes") or ""))

    def summary(self) -> str:
        lines = [self.goal]
        lines += [f"{t.id} • {t.owner} • {t.title}" + (f"  [{', '.join(t.files)}]" if t.files else "") for t in self.tasks]
        lines += ["Test  " + t for t in self.tests]
        return "\n".join(lines)


PLAN_PROMPT = """Sen ekibin planlayıcısısın. Görevi analiz et ve Codex ile Claude arasında paylaştır.
Kurallar:
- En ucuz yol: az ve net görev (en fazla 5). Uygulama işlerinin çoğu Codex'e.
- Claude'a yalnızca mimari, arayüz metni, dokümantasyon gibi açıkça daha iyi yapacağı işleri ver.
- Her görev için dokunacağı dosyaları "files" içinde yaz; aynı dosyaya iki sahip verme.
- Çalıştırılacak test komutlarını "tests" içine yaz.
- İnceleme/gözden geçirme görevi ekleme: inceleme ayrı adımda otomatik yapılır.
Yalnızca şu biçimde tek bir JSON bloğu döndür:
```json
{{"goal": "...", "tasks": [{{"id": "T1", "owner": "Codex", "title": "...", "detail": "...", "files": ["..."]}}],
 "tests": ["..."], "notes": "..."}}
```
{context}Görev: {task}"""

BUILD_PROMPT = """Ekip hedefi: {goal}
Senin görevin ({id}): {title}
Ayrıntı: {detail}
Dokunacağın dosyalar: {files}
Diğer görevler: {others}
Yalnızca bu klasörde çalış. İş bitince şu testleri çalıştır: {tests}
Sonunda kısa rapor ver: ne değişti, test sonucu ne oldu, kalan risk ne."""

FIX_PROMPT = """Hedef: {goal}
{reviewer} kodunu inceledi ve düzeltme istedi:
{issues}
Bu sorunları düzelt, testleri tekrar çalıştır ({tests}) ve kısa rapor ver."""

REVIEW_PROMPT = """Ekip hedefi: {goal}
Plan:
{plan}
Uygulayıcı raporları:
{reports}
Aşağıdaki diff'i incele. Yalnızca gerçek hataları, eksikleri ve riskleri bildir; zevk meselesi yazma.
Yalnızca şu biçimde tek bir JSON bloğu döndür:
```json
{{"approved": true, "summary": "...", "issues": [{{"severity": "high|medium|low", "file": "...", "detail": "...", "owner": "Codex"}}]}}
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
        if git(self.project, "status", "--porcelain").strip():
            self.bus.say("Uyarı", "Projede commit'lenmemiş değişiklikler var. Ekip son commit üzerinden çalışacak; "
                         "bu değişiklikler görünmeyecek.", "DUO")
        base = git(self.project, "rev-parse", "HEAD").strip()
        key = hashlib.sha1(str(self.project).lower().encode()).hexdigest()[:10]
        path = config.WORKTREES / key / run_id
        path.parent.mkdir(parents=True, exist_ok=True)
        branch = f"obliterated/{run_id}"
        git(self.project, "worktree", "add", "-q", "-b", branch, str(path), "HEAD")
        return path, branch, base

    def diff(self, tree: Path) -> str:
        git(tree, "add", "-A")
        return git(tree, "diff", "--cached", "--stat", "--patch", "HEAD")

    # ------------------------------------------------------------------ flow
    def run(self, task: str, context: str = "") -> DuoResult:
        jobs = self.team.jobs
        run_id = "duo-" + time.strftime("%Y%m%d-%H%M%S")
        self.bus.phase("Çalışma kopyası hazırlanıyor")
        tree, branch, base = self.worktree(run_id)
        record = {"run": run_id, "branch": branch, "worktree": str(tree), "base": base, "status": "running", "task": task}
        self.store.put("last_duo", json.dumps(record, ensure_ascii=False))
        self.post(run_id, "Sistem", "Ekip", "başlangıç", f"Ayrı Git çalışma kopyası: {tree}\nDal: {branch}")

        # 1. Plan
        self.bus.phase("Claude planlıyor")
        prompt = PLAN_PROMPT.format(task=task, context=("Bağlam:\n" + context + "\n\n") if context else "")
        plan = Plan.parse(self.team.ask("Claude", prompt, readonly=True, cwd=tree, label="Plan").text, task)
        self.post(run_id, "Claude", "Codex", "plan", plan.summary())
        jobs.check()

        # 2. Build (owners in parallel when their files do not overlap)
        reports = self.build(run_id, plan, tree)
        jobs.check()

        # 3. Review / fix loop
        verdict: dict = {}
        for round_no in range(1, self.max_rounds + 2):
            diff = self.diff(tree)
            if not diff.strip():
                self.post(run_id, "Sistem", "Ekip", "sonuç", "Hiç dosya değişmedi.")
                record["status"] = "empty"
                break
            verdict = self.review(run_id, plan, reports, diff, tree)
            if verdict.get("approved"):
                record["status"] = "approved"
                break
            if round_no > self.max_rounds:
                record["status"] = "needs-attention"
                break
            reports = self.fix(run_id, plan, verdict, tree, round_no)
            jobs.check()

        # 4. Commit on the run branch and save the diff
        result = DuoResult(run_id, record["status"], branch, str(tree), summary=verdict.get("summary", ""))
        if record["status"] in ("approved", "needs-attention"):
            git(tree, "add", "-A")
            git(tree, "-c", "user.name=Obliterated", "-c", "user.email=obliterated@localhost", "commit", "-q",
                "-m", f"Obliterated DUO: {plan.goal[:60]}", "-m", plan.summary())
            patch = git(tree, "diff", f"{base}..HEAD")
            runs = config.DATA / "runs"
            runs.mkdir(parents=True, exist_ok=True)
            path = runs / f"{run_id}.diff"
            path.write_text(patch, encoding="utf-8")
            result.diff_path = str(path)
            record["diff"] = str(path)
        self.store.put("last_duo", json.dumps(record, ensure_ascii=False))
        if record["status"] == "approved" and self.auto_apply:
            self.bus.say("Sistem", apply_last(self.store, self.project), "Otonom")
            result.status = "applied"
        return result

    def build(self, run_id: str, plan: Plan, tree: Path) -> dict[str, str]:
        queues: dict[str, list[Task]] = {}
        for task in plan.tasks:
            queues.setdefault(task.owner, []).append(task)
        files = {owner: {f.lower() for t in tasks for f in t.files} for owner, tasks in queues.items()}
        concurrent = (len(queues) == 2 and all(files.values())
                      and not set.intersection(*files.values()))
        tests = ", ".join(plan.tests) or "projede uygun test varsa"

        def work(owner: str) -> dict[str, str]:
            done = {}
            for task in queues[owner]:
                self.team.jobs.check()
                others = "; ".join(f"{t.id} {t.owner}: {t.title}" for t in plan.tasks if t is not task) or "yok"
                self.post(run_id, "Claude", owner, f"görev {task.id}", f"{task.title}\n{task.detail}".strip())
                prompt = BUILD_PROMPT.format(goal=plan.goal, id=task.id, title=task.title, detail=task.detail or "-",
                                             files=", ".join(task.files) or "gerektiği kadar", others=others,
                                             tests=tests)
                report = self.team.ask(owner, prompt, cwd=tree, label=f"Uygulama {task.id}").text
                self.post(run_id, owner, OTHER[owner], f"rapor {task.id}", report[:4000])
                done[task.id] = f"{owner} ({task.id}): {report[:3000]}"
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
        verdicts = []
        for reviewer in reviewers:
            self.bus.phase(f"{reviewer} inceliyor")
            prompt = REVIEW_PROMPT.format(goal=plan.goal, plan=plan.summary(), reports="\n\n".join(reports.values()),
                                          diff=diff[:MAX_DIFF] + ("\n…(kısaltıldı)" if len(diff) > MAX_DIFF else ""))
            text = self.team.ask(reviewer, prompt, readonly=True, cwd=tree, label="İnceleme").text
            verdict = extract_json(text) or {"approved": False, "summary": text[:1500],
                                             "issues": [{"severity": "medium", "detail": text[:1500]}]}
            issues = verdict.get("issues") or []
            # a reviewer may approve with low-severity notes; any high/medium issue blocks approval
            blocking = [i for i in issues if str(i.get("severity", "medium")).lower() in ("high", "medium")]
            verdict["approved"] = bool(verdict.get("approved")) and not blocking
            for issue in issues:
                issue.setdefault("owner", OTHER[reviewer])
            body = verdict.get("summary", "") + "".join(
                f"\n• [{i.get('severity', '?')}] {i.get('file', '')} {i.get('detail', '')}" for i in issues)
            self.post(run_id, reviewer, OTHER[reviewer], "onay" if verdict["approved"] else "düzeltme isteği", body.strip())
            verdicts.append(verdict)
        merged = {"approved": all(v["approved"] for v in verdicts),
                  "summary": " | ".join(v.get("summary", "") for v in verdicts if v.get("summary")),
                  "issues": [i for v in verdicts for i in v.get("issues") or []]}
        return merged

    def fix(self, run_id: str, plan: Plan, verdict: dict, tree: Path, round_no: int) -> dict[str, str]:
        by_owner: dict[str, list[dict]] = {}
        for issue in verdict.get("issues") or []:
            if str(issue.get("severity", "medium")).lower() == "low":
                continue
            owner = str(issue.get("owner", "Codex")).title()
            by_owner.setdefault(owner if owner in OTHER else "Codex", []).append(issue)
        reports = {}
        for owner, issues in by_owner.items():
            self.bus.phase(f"{owner} düzeltiyor • tur {round_no}")
            text = "\n".join(f"- [{i.get('severity', '?')}] {i.get('file', '')}: {i.get('detail', '')}" for i in issues)
            prompt = FIX_PROMPT.format(goal=plan.goal, reviewer=OTHER[owner], issues=text,
                                       tests=", ".join(plan.tests) or "uygun testler")
            report = self.team.ask(owner, prompt, cwd=tree, label=f"Düzeltme • tur {round_no}").text
            self.post(run_id, owner, OTHER[owner], f"düzeltme raporu {round_no}", report[:4000])
            reports[owner] = f"{owner} düzeltme: {report[:3000]}"
        return reports


def last_run(store: Store) -> dict | None:
    raw = store.get("last_duo")
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def apply_last(store: Store, project: Path) -> str:
    record = last_run(store)
    if not record:
        raise RuntimeError("Uygulanacak DUO çalışması yok.")
    if record.get("status") not in ("approved", "needs-attention"):
        raise RuntimeError(f"Son DUO çalışması uygulanamaz: {record.get('status')}.")
    branch = record["branch"]
    out = git(project, "merge", "--squash", branch, check=False, both=True)
    if "CONFLICT" in out or git(project, "diff", "--name-only", "--diff-filter=U").strip():
        raise RuntimeError("Birleştirmede çakışma var. Çakışan dosyaları düzeltip commit'le.\n" + out[-1500:])
    staged = git(project, "diff", "--cached", "--stat")
    if not staged.strip():
        raise RuntimeError("Değişiklik aktarılamadı.\n" + out[-1500:])
    tree = Path(record["worktree"])
    if tree.exists():
        git(project, "worktree", "remove", "--force", str(tree), check=False)
    record["status"] = "applied"
    store.put("last_duo", json.dumps(record, ensure_ascii=False))
    return f"Değişiklikler projeye aktarıldı ve hazırlandı (commit'lenmedi). Dal korunuyor: {branch}\n{staged}"


PARALLEL_ROLES = {"Claude": "Gereksinimleri, kullanıcı deneyimini, mimariyi ve sınır durumlarını incele.",
                  "Codex": "Kodun uygulamasını, olası hataları ve test kapsamını incele."}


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
                    f"Kendi ilk değerlendirmen:\n{reports[actor]}\n\n{other} raporu:\n{reports[other]}\n\n"
                    "Diğer raporu kanıtlarla değerlendir. Uzlaştığınız ve ayrıldığınız noktaları belirt.")
                prompt = f"Yalnızca incele, dosya değiştirme. Kısa yanıt ver.\n{task}\n\n{instruction}"
                label = "Karşı değerlendirme" if turn else "İlk inceleme"
                pending[pool.submit(team.ask, actor, prompt, readonly=True, label=label)] = actor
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
