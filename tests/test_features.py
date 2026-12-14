"""Commit after apply, cleanup, budget, mid-run notes and the local test runner."""
import json
import subprocess
import sys
import os
import threading
import time

import pytest
from conftest import FakeProvider
from test_collab import make_team, reply, write
from test_controller import fake_team_factory, messages, wait_idle

from obliterated import collab, tools
from obliterated.controller import Controller
from obliterated.procs import Jobs
from obliterated.providers import ProviderError, Reply


def log(repo):
    return subprocess.run(["git", "log", "--format=%s"], cwd=repo, capture_output=True, text=True).stdout.split("\n")


def approved_run(bus, repo, text="print('hello')\n"):
    plan = {"goal": "add hello", "tasks": [{"id": "T1", "owner": "Codex", "title": "hello", "files": ["hello.py"]}]}
    team, store = make_team(bus, repo, [reply(plan), reply({"approved": True, "summary": "ok", "issues": []})],
                            [write("hello.py", text)])
    assert collab.Duo(team, bus, store, repo).run("hello").status == "approved"
    return store


def test_kaydet_commits_applied_run(bus, repo):
    store = approved_run(bus, repo)
    collab.apply_last(store, repo)
    text = collab.commit_project(repo, collab.default_message(store))
    assert "Commit'lendi" in text and log(repo)[0] == "Obliterated: add hello"
    with pytest.raises(RuntimeError, match="Commit'lenecek"):
        collab.commit_project(repo, "boş")


def test_kaydet_never_adds_untracked(bus, repo):
    (repo / "secret.env").write_text("KEY=1", encoding="utf-8")
    (repo / "app.py").write_text("print('changed')\n", encoding="utf-8")
    collab.commit_project(repo, "m")
    tracked = subprocess.run(["git", "ls-files"], cwd=repo, capture_output=True, text=True).stdout.split()
    assert "secret.env" not in tracked


def test_autocommit_after_apply(bus, repo):
    store = approved_run(bus, repo)
    store.put("autocommit", "aç")
    assert "Commit'lendi" in collab.apply_last(store, repo)
    assert log(repo)[0] == "Obliterated: add hello"
    assert not subprocess.run(["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True).stdout


def test_cleanup_keeps_pending_run(bus, repo):
    store = approved_run(bus, repo)
    first = collab.last_run(store)
    collab.apply_last(store, repo)
    collab.commit_project(repo, "first")
    store2 = approved_run(bus, repo, "print('hello again')\n")  # second run, not applied yet
    pending = collab.last_run(store2)
    text = collab.cleanup(store2, repo)
    branches = subprocess.run(["git", "branch", "--format=%(refname:short)"], cwd=repo, capture_output=True,
                              text=True).stdout.split()
    assert first["branch"] not in branches and pending["branch"] in branches
    assert "korundu" in text
    from pathlib import Path
    assert Path(pending["worktree"]).exists()
    assert collab.apply_last(store2, repo)  # still applicable after cleanup


def test_budget_stops_next_call(bus, repo):
    team, store = make_team(bus, repo, [], [])
    store.put("budget", "0.10")

    class Costly(FakeProvider):
        def run(self, request, stream, jobs):
            self.requests.append(request)
            return Reply("ok", {"input_tokens": 1}, cost=0.12)
    team.providers["Claude"] = Costly("Claude", [])
    team.ask("Claude", "bir")
    with pytest.raises(ProviderError, match="Bütçe doldu"):
        team.ask("Claude", "iki")
    team.reset()
    team.ask("Claude", "yeni görev")  # the limit is per task


def test_note_reaches_next_turn(bus, repo):
    team, store = make_team(bus, repo, [lambda r: "a", lambda r: "b"], [])
    team.intervene("Claude", "utils.py'ye dokunma")
    team.ask("Claude", "ilk")
    team.ask("Claude", "ikinci")
    first, second = team.providers["Claude"].requests
    assert "utils.py'ye dokunma" in first.prompt and "utils.py" not in second.prompt


def test_at_mention_during_duo_is_a_note_not_queued(bus, events, repo):
    gate = threading.Event()
    seen = []

    def plan(request):
        gate.wait(5)
        return "```json\n" + json.dumps({"goal": "g", "tasks": [{"id": "T1", "owner": "Codex", "title": "t"}]}) + "\n```"

    def build(request):
        seen.append(request.prompt)
        (request.cwd / "x.py").write_text("x = 1\n", encoding="utf-8")
        return "done"
    approve = lambda r: '```json\n{"approved": true, "summary": "ok", "issues": []}\n```'  # noqa: E731
    c = Controller(bus, repo, fake_team_factory({"Claude": [plan, approve], "Codex": [build], "Yerel": []}))
    c.submit("/duo x ekle")
    c.submit("@codex use snake_case")
    assert not c.pending
    gate.set()
    wait_idle(c)
    assert "use snake_case" in seen[0]
    assert any(e.kind == "board" and e.meta.get("topic") == "müdahale" for e in events)


def test_queue_drain_is_atomic(bus, events, repo):
    """A line typed while the queue drains must not start a second job alongside the queued one."""
    c = Controller(bus, repo, fake_team_factory({"Claude": [], "Codex": [lambda r: "1", lambda r: "2", lambda r: "3"],
                                                 "Yerel": []}))
    c.busy = True
    c.channel = "codex"
    c.pending.append("/codex iki")
    with c.lock:  # while finish() holds the lock, UI input waits
        t = threading.Thread(target=c.submit, args=("@codex üç",))
        t.start()
        t.join(0.2)
        assert t.is_alive()
        c.finish()
    t.join(5)
    for _ in range(3):
        wait_idle(c)
        time.sleep(0.2)
    assert [m.body for m in messages(events, "Codex")] == ["1", "2"]  # one after the other, never together


def test_settings_for_new_commands(bus, events, repo):
    c = Controller(bus, repo, fake_team_factory({"Claude": [], "Codex": [], "Yerel": []}))
    c.submit("/bütçe 0,5")
    c.submit("/testler aç")
    c.submit("/kaydet otomatik aç")
    assert c.store.get("budget") == "0.5" and c.store.flag("run_tests") and c.store.flag("autocommit")
    c.submit("/bütçe -3")
    assert "dolar" in messages(events, "Uyarı")[-1].body
    c.submit("/bütçe kapa")
    assert c.store.get("budget") == ""


@pytest.mark.parametrize("command", ["pytest; del x", "pytest | more", "pytest ../other", "pytest C:/x",
                                     "powershell -c pytest", "python evil.py", "npm install"])
def test_test_command_refuses(command):
    assert tools.test_command(command) is None


@pytest.fixture
def venv_path(monkeypatch):
    monkeypatch.setenv("PATH", os.path.dirname(sys.executable) + os.pathsep + os.environ["PATH"])


def test_run_tests_pass_fail_and_refused(repo, venv_path):
    (repo / "test_ok.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    (repo / "test_bad.py").write_text("def test_bad():\n    assert False\n", encoding="utf-8")
    py = "python" if sys.platform == "win32" else "python3"
    jobs = Jobs()
    assert tools.run_tests(jobs, repo, [f"{py} -m pytest -q test_ok.py"])[0] == "passed"
    state, report = tools.run_tests(jobs, repo, [f"{py} -m pytest -q test_bad.py"])
    assert state == "failed" and "çıkış 1" in report
    assert tools.run_tests(jobs, repo, ["curl x"])[0] == "unverified"


def test_duo_uses_local_runner(bus, repo, venv_path):
    py = "python" if sys.platform == "win32" else "python3"
    plan = {"goal": "g", "tasks": [{"id": "T1", "owner": "Codex", "title": "t", "files": ["test_x.py"]}],
            "tests": [f"{py} -m pytest -q test_x.py"]}
    team, store = make_team(bus, repo, [reply(plan), reply({"approved": True, "summary": "ok", "issues": []})],
                            [write("test_x.py", "def test_x():\n    assert 1\n")])
    store.put("run_tests", "aç")
    assert collab.Duo(team, bus, store, repo).run("g").status == "approved"
    assert collab.last_run(store)["validation"]["state"] == "passed"
    assert len(team.providers["Codex"].requests) == 1  # no Codex call for the tests
