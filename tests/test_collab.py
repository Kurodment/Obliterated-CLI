import json
import subprocess

from conftest import FakeProvider

from obliterated import collab
from obliterated.store import Store
from obliterated.team import Team


def test_extract_json_fenced_and_bare():
    assert collab.extract_json('önce\n```json\n{"a": 1}\n```') == {"a": 1}
    assert collab.extract_json('Sonuç: {"b": {"c": "}"}} son') == {"b": {"c": "}"}}
    assert collab.extract_json("json yok") is None


def test_plan_falls_back_to_single_codex_task():
    plan = collab.Plan.parse("Önce şunu yap, sonra bunu.", "hedef")
    assert len(plan.tasks) == 1 and plan.tasks[0].owner == "Codex"


def test_plan_drops_review_only_tasks():
    plan = collab.Plan.parse(json.dumps({"goal": "g", "tasks": [
        {"owner": "Codex", "title": "kod yaz", "files": ["a.py"]},
        {"owner": "Claude", "title": "Gözden geçirme"}]}), "g")
    assert [t.owner for t in plan.tasks] == ["Codex"]


def write(name, text):
    def step(request):
        (request.cwd / name).write_text(text, encoding="utf-8")
        return f"{name} yazıldı, testler geçti."
    return step


def reply(obj):
    return lambda request: "```json\n" + json.dumps(obj) + "\n```"


def make_team(bus, repo, claude_script, codex_script):
    store = Store(repo)
    team = Team(bus, store, repo, {"Claude": FakeProvider("Claude", claude_script),
                                   "Codex": FakeProvider("Codex", codex_script),
                                   "Yerel": FakeProvider("Yerel", [])})
    return team, store


def test_duo_plan_build_review_fix_apply(bus, events, repo):
    plan = {"goal": "selam ekle", "tasks": [{"id": "T1", "owner": "Codex", "title": "selam.py", "files": ["selam.py"]}],
            "tests": ["python selam.py"]}
    team, store = make_team(bus, repo, [
        reply(plan),
        reply({"approved": False, "summary": "eksik", "issues": [{"severity": "high", "file": "selam.py",
                                                                   "detail": "satır sonu yok"}]}),
        reply({"approved": True, "summary": "tamam", "issues": []}),
    ], [write("selam.py", "print('selam')"), write("selam.py", "print('selam')\n")])
    result = collab.Duo(team, bus, store, repo, max_rounds=2).run("selam.py ekle")
    assert result.status == "approved"
    codex = team.providers["Codex"]
    assert not codex.requests[0].readonly and codex.requests[0].cwd != repo  # built in the worktree
    assert team.providers["Claude"].requests[0].readonly
    assert "satır sonu yok" in codex.requests[1].prompt
    topics = [e.meta["topic"] for e in events if e.kind == "board"]
    assert topics[:2] == ["başlangıç", "plan"] and "düzeltme isteği" in topics and topics[-1] == "onay"
    assert len(store.board()) == len(topics)
    assert not (repo / "selam.py").exists()  # nothing touches the user's checkout before /uygula
    message = collab.apply_last(store, repo)
    assert "aktarıldı" in message and (repo / "selam.py").read_text() == "print('selam')\n"
    assert collab.last_run(store)["status"] == "applied"


def test_duo_runs_owners_concurrently_on_disjoint_files(bus, repo):
    plan = {"goal": "iki dosya", "tasks": [
        {"id": "T1", "owner": "Codex", "title": "kod", "files": ["a.py"]},
        {"id": "T2", "owner": "Claude", "title": "doküman", "files": ["DOC.md"]}]}
    approve = reply({"approved": True, "summary": "ok", "issues": []})
    team, store = make_team(bus, repo, [reply(plan), write("DOC.md", "# doc\n"), approve],
                            [write("a.py", "x = 1\n"), approve])
    result = collab.Duo(team, bus, store, repo).run("iki dosya")
    assert result.status == "approved"
    changed = subprocess.run(["git", "show", "--name-only", "--format=", result.branch], cwd=repo,
                             capture_output=True, text=True).stdout.split()
    assert sorted(changed) == ["DOC.md", "a.py"]
    # cross review: Codex reviewed Claude's work and Claude reviewed Codex's
    assert team.providers["Codex"].requests[-1].readonly and team.providers["Claude"].requests[-1].readonly


def test_duo_low_severity_does_not_block(bus, repo):
    plan = {"goal": "g", "tasks": [{"id": "T1", "owner": "Codex", "title": "t"}]}
    team, store = make_team(bus, repo, [
        reply(plan), reply({"approved": True, "summary": "küçük not", "issues": [{"severity": "low", "detail": "isim"}]})],
        [write("b.py", "y = 2\n")])
    assert collab.Duo(team, bus, store, repo).run("g").status == "approved"


def test_duo_gives_up_after_max_rounds(bus, repo):
    plan = {"goal": "g", "tasks": [{"id": "T1", "owner": "Codex", "title": "t"}]}
    reject = reply({"approved": False, "summary": "hayır", "issues": [{"severity": "high", "detail": "bozuk"}]})
    team, store = make_team(bus, repo, [reply(plan), reject, reject], [write("c.py", "1\n"), write("c.py", "2\n")])
    assert collab.Duo(team, bus, store, repo, max_rounds=1).run("g").status == "needs-attention"
