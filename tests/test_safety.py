"""Regression tests for the findings of the first Codex/Clodex audit (commit bd28222)."""
import json
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from conftest import FakeProvider, git
from test_collab import make_team, reply, write
from test_controller import fake_team_factory, messages, wait_idle

from obliterated import collab, tools
from obliterated.controller import Controller
from obliterated.procs import Jobs, Stopped
from obliterated.providers import ProviderError, Request, codex, local

APPROVE = reply({"approved": True, "summary": "ok", "issues": []})
PLAN = reply({"goal": "g", "tasks": [{"id": "T1", "owner": "Codex", "title": "t", "files": ["f.py"]}]})


def approved_run(bus, repo, content="x = 1\n", **duo):
    team, store = make_team(bus, repo, [PLAN, APPROVE], [write("f.py", content)])
    result = collab.Duo(team, bus, store, repo, **duo).run("g")
    return result, store


# ---------------------------------------------------------------- apply_last
def test_apply_refuses_dirty_checkout_and_keeps_run(bus, repo):
    result, store = approved_run(bus, repo)
    (repo / "app.py").write_text("print('local edit')\n", encoding="utf-8")
    git(repo, "add", "app.py")  # staged user change must not be mistaken for the merge result
    with pytest.raises(RuntimeError, match="commit'lenmemiş"):
        collab.apply_last(store, repo)
    assert collab.last_run(store)["status"] == "approved"
    assert not (repo / "f.py").exists()


def test_apply_reports_conflict_and_does_not_mark_applied(bus, repo):
    result, store = approved_run(bus, repo)
    (repo / "f.py").write_text("x = 2\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "user")
    with pytest.raises(RuntimeError):
        collab.apply_last(store, repo)
    assert collab.last_run(store)["status"] == "approved"


def test_apply_refuses_branch_changed_after_review(bus, repo):
    result, store = approved_run(bus, repo)
    tree = repo.parent / "unused"
    worktree = collab.last_run(store)["worktree"]
    (__import__("pathlib").Path(worktree) / "evil.py").write_text("boom\n", encoding="utf-8")
    git(worktree, "add", "-A")
    git(worktree, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "sneaky")
    with pytest.raises(RuntimeError, match="incelenen"):
        collab.apply_last(store, repo)
    assert not tree.exists()


def test_autonomous_applies_only_when_approved(bus, repo):
    result, store = approved_run(bus, repo, auto_apply=True)
    assert result.status == "applied" and (repo / "f.py").read_text() == "x = 1\n"


# ---------------------------------------------------------------- review integrity
def test_review_sees_changes_the_agent_committed_itself(bus, repo):
    def commit_it(request):
        (request.cwd / "f.py").write_text("y = 1\n", encoding="utf-8")
        git(request.cwd, "add", "-A")
        git(request.cwd, "-c", "user.name=a", "-c", "user.email=a@a", "commit", "-qm", "agent")
        return "commit'ledim"
    team, store = make_team(bus, repo, [PLAN, APPROVE], [commit_it])
    result = collab.Duo(team, bus, store, repo).run("g")
    assert result.status == "approved"  # not "empty"
    assert "f.py" in team.providers["Claude"].requests[-1].prompt


def test_large_diff_is_reviewed_in_chunks(bus, repo, monkeypatch):
    monkeypatch.setattr(collab, "MAX_DIFF", 400)

    def big(request):
        for n in range(4):
            (request.cwd / f"m{n}.py").write_text("\n".join(f"v{i} = {i}" for i in range(40)), encoding="utf-8")
        return "ok"
    team, store = make_team(bus, repo, [PLAN] + [APPROVE] * 30, [big])
    assert collab.Duo(team, bus, store, repo).run("g").status == "approved"
    reviews = team.providers["Claude"].requests[1:]
    assert len(reviews) > 1
    shown = "".join(r.prompt for r in reviews)
    assert all(f"m{n}.py" in shown for n in range(4))


def test_split_diff_never_drops_content():
    diff = "".join(f"diff --git a/{n} b/{n}\n" + "+x\n" * 50 for n in range(5))
    chunks = collab.split_diff(diff, 120)
    assert "".join(chunks) == diff and all(len(c) <= 120 for c in chunks)


@pytest.mark.parametrize("data", [
    {"approved": "false", "issues": []},
    {"approved": 1, "issues": []},
    {"approved": True, "issues": [{"severity": "critical", "detail": "x"}]},
    {"approved": True, "issues": ["bir sorun"]},
    None,
])
def test_verdicts_fail_closed(data):
    assert collab.normalize_verdict(data, "metin", "Codex")["approved"] is False


def test_verdict_shapes_are_normalized():
    verdict = collab.normalize_verdict({"approved": False, "issues": "tek sorun"}, "", "Codex")
    assert verdict["issues"][0]["detail"] == "tek sorun" and verdict["issues"][0]["owner"] == "Codex"
    assert collab.normalize_verdict({"approved": True, "issues": [{"severity": "low", "detail": "x"}]},
                                    "", "Codex")["approved"] is True


def test_plan_accepts_files_as_string():
    plan = collab.Plan.parse(json.dumps({"tasks": [{"owner": "Codex", "title": "t", "files": "a.py, b.py"}]}), "g")
    assert plan.tasks[0].files == ["a.py", "b.py"]


def test_rejection_without_issues_still_gets_a_fix_round(bus, repo):
    team, store = make_team(bus, repo, [PLAN, reply({"approved": False, "summary": "testler yetersiz"}), APPROVE],
                            [write("f.py", "1\n"), write("f.py", "2\n")])
    assert collab.Duo(team, bus, store, repo).run("g").status == "approved"
    assert "testler yetersiz" in team.providers["Codex"].requests[1].prompt


def test_failed_run_records_status_and_keeps_worktree(bus, repo):
    def boom(request):
        raise ProviderError("Codex düştü")
    team, store = make_team(bus, repo, [PLAN], [boom])
    with pytest.raises(ProviderError):
        collab.Duo(team, bus, store, repo).run("g")
    record = collab.last_run(store)
    assert record["status"] == "failed" and "Codex düştü" in record["error"]
    assert __import__("pathlib").Path(record["worktree"]).exists()
    with pytest.raises(RuntimeError, match="uygulanamaz"):
        collab.apply_last(store, repo)


def test_parallel_cross_review_and_one_failure(bus, events, repo):
    team, store = make_team(bus, repo, [lambda r: "Claude raporu", lambda r: "Claude karşı"],
                            [lambda r: "Codex raporu", lambda r: "Codex karşı"])
    reports = collab.parallel(team, bus, store, "incele")
    assert reports == {"Claude": "Claude karşı", "Codex": "Codex karşı"}
    assert "Codex raporu" in team.providers["Claude"].requests[1].prompt
    team, store = make_team(bus, repo, [lambda r: "yalnız Claude"], [])
    assert collab.parallel(team, bus, store, "incele") == {"Claude": "yalnız Claude"}


# ---------------------------------------------------------------- providers and processes
def script_codex(lines, code):
    body = "import sys,json\nfor l in %r: print(json.dumps(l))\nsys.exit(%d)" % (lines, code)
    provider = codex.Codex(exe=sys.executable)
    provider.args = lambda request: [sys.executable, "-c", body]
    return provider


def test_codex_failure_after_progress_text_is_an_error(bus, tmp_path):
    message = {"type": "item.completed", "item": {"type": "agent_message", "text": "Başlıyorum"}}
    for lines, code in ([message, {"type": "turn.failed", "error": {"message": "kota"}}], 0), ([message], 1):
        with pytest.raises(ProviderError):
            script_codex(lines, code).run(Request("p", cwd=tmp_path), bus.stream("Codex"), Jobs())
    ok = [{"type": "error", "message": "Reconnecting 1/5"}, message, {"type": "turn.completed", "usage": {}}]
    assert script_codex(ok, 0).run(Request("p", cwd=tmp_path), bus.stream("Codex"), Jobs()).text == "Başlıyorum"


def test_jobs_stream_and_cancel_real_process(tmp_path):
    jobs = Jobs()
    outcome = {}
    lines = list(jobs.stream("T", [sys.executable, "-c", "import sys;print('a');print('b');sys.stderr.write('err')"],
                             cwd=tmp_path, outcome=outcome))
    assert lines == ["a", "b"] and outcome["code"] == 0 and "err" in outcome["stderr"]
    slow = [sys.executable, "-u", "-c", "import time\nfor i in range(100):\n print(i, flush=True); time.sleep(0.1)"]
    threading.Timer(0.5, jobs.cancel, args=("T",)).start()
    started = time.monotonic()
    with pytest.raises(Stopped):
        for _ in jobs.stream("T", slow, cwd=tmp_path):
            pass
    assert time.monotonic() - started < 5 and not jobs.running["T"]


class _Stalled(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        time.sleep(5)  # never answers in time


def test_local_model_stops_while_server_stalls(bus, monkeypatch):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Stalled)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(local, "STUDIO", f"http://127.0.0.1:{server.server_port}/v1/")
    jobs = Jobs()
    threading.Timer(0.3, jobs.cancel).start()
    started = time.monotonic()
    try:
        with pytest.raises(Stopped):
            local.Local().run(Request("x", cwd=".", model="LM/m"), bus.stream("Yerel"), jobs)
    finally:
        server.shutdown()
    assert time.monotonic() - started < 2


def test_read_file_stays_inside_project(repo):
    assert "print" in tools.read_file(repo, "app.py")
    with pytest.raises(ValueError):
        tools.read_file(repo, "../outside.txt")


# ---------------------------------------------------------------- controller gates
def test_stop_cancels_running_agent_and_clears_queue(bus, events, repo):
    def waits_for_stop(request):
        while True:
            controller.team.jobs.check("Codex")
            time.sleep(0.02)
    controller = Controller(bus, repo, fake_team_factory({"Claude": [], "Codex": [waits_for_stop], "Yerel": []}))
    controller.submit("@codex uzun iş")
    controller.submit("sonraki")
    assert len(controller.pending) == 1
    controller.submit("/durdur")
    wait_idle(controller)
    assert any(m.body == "Durduruldu." for m in messages(events, "Sistem"))
    assert not controller.pending


def test_stop_single_agent(bus, events, repo):
    def waits(request):
        while True:
            controller.team.jobs.check("Codex")
            time.sleep(0.02)
    controller = Controller(bus, repo, fake_team_factory({"Claude": [], "Codex": [waits], "Yerel": []}))
    controller.submit("@codex iş")
    with pytest.raises(ValueError):
        controller.route("/durdur herkes")
    controller.submit("/durdur codex")
    wait_idle(controller)


@pytest.mark.parametrize("command", ["/terminal dir", "/duo yaz", "/otonom yaz", "/uygula", "/clodex yaz"])
def test_read_only_blocks_writes(bus, events, repo, command):
    controller = Controller(bus, repo, fake_team_factory({"Claude": [], "Codex": [], "Yerel": []}))
    controller.submit("/izin oku")
    controller.submit(command)
    wait_idle(controller)
    assert "Salt okunur" in messages(events, "Uyarı")[-1].body


def test_read_only_forces_readonly_requests(bus, repo):
    controller = Controller(bus, repo, fake_team_factory({"Claude": [lambda r: "ok"], "Codex": [], "Yerel": []}))
    controller.submit("/izin oku")
    controller.submit("@claude bak")
    wait_idle(controller)
    assert controller.team.providers["Claude"].requests[0].readonly


def test_router_redirect_is_read_only(bus, events, repo):
    controller = Controller(bus, repo, fake_team_factory({"Claude": [], "Codex": [lambda r: "yaptım"], "Yerel": []}))
    controller.store.put("local", "m")
    controller.submit("/yönlendir aç")

    class Classifier:
        def complete(self, *args, **kwargs):
            return '{"route": "codex", "reason": "küçük iş"}'
    controller.router.local = Classifier()
    controller.submit("/duo dosyayı değiştir")
    wait_idle(controller)
    request = controller.team.providers["Codex"].requests[0]
    assert request.readonly and request.cwd == controller.project
