"""Regression tests for the findings of the first Codex/Clodex audit (commit bd28222)."""
import json
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from pathlib import Path

import pytest
from conftest import FakeProvider, git
from test_collab import make_team, reply, write
from test_controller import fake_team_factory, messages, wait_idle

from obliterated import collab, tools
from obliterated.controller import Controller
from obliterated.procs import Jobs, Stopped
from obliterated.providers import ProviderError, Request, claude, codex, local

def validation(*commands, exit_code=0):
    return reply({"tests": [{"command": c, "exit_code": exit_code, "summary": "sonuç"} for c in commands]})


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
    with pytest.raises(RuntimeError, match="çakışma") as error:
        collab.apply_last(store, repo)
    assert "f.py" in str(error.value)
    assert collab.last_run(store)["status"] == "approved" and Path(collab.last_run(store)["worktree"]).exists()


def test_apply_refuses_branch_changed_after_review(bus, repo):
    result, store = approved_run(bus, repo)
    worktree = Path(collab.last_run(store)["worktree"])
    (worktree / "evil.py").write_text("boom\n", encoding="utf-8")
    git(worktree, "add", "-A")
    git(worktree, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "sneaky")
    with pytest.raises(RuntimeError, match="incelenen"):
        collab.apply_last(store, repo)
    assert not (repo / "evil.py").exists() and not (repo / "f.py").exists()
    assert not git_out(repo, "status", "--porcelain").strip()
    assert collab.last_run(store)["status"] == "approved" and worktree.exists()


def git_out(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True).stdout


def test_apply_never_overwrites_ignored_local_files(bus, repo):
    (repo / ".gitignore").write_text("f.py\n", encoding="utf-8")
    git(repo, "add", ".gitignore")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "ignore")
    team, store = make_team(bus, repo, [PLAN, APPROVE], [force_add("f.py", "agent\n")])
    collab.Duo(team, bus, store, repo).run("g")
    (repo / "f.py").write_text("SECRET=1\n", encoding="utf-8")  # the user's ignored local file
    with pytest.raises(RuntimeError, match="yoksayılan"):
        collab.apply_last(store, repo)
    assert (repo / "f.py").read_text() == "SECRET=1\n"


def force_add(name, text):
    def step(request):
        (request.cwd / name).write_text(text, encoding="utf-8")
        git(request.cwd, "add", "-f", name)
        git(request.cwd, "-c", "user.name=a", "-c", "user.email=a@a", "commit", "-qm", "agent")
        return "ok"
    return step


def test_autonomous_failure_keeps_run_approved(bus, repo):
    (repo / "app.py").write_text("dirty\n", encoding="utf-8")  # transfer will be refused
    result, store = approved_run(bus, repo, auto_apply=True)
    assert result.status == "approved" and collab.last_run(store)["status"] == "approved"
    git(repo, "checkout", "--", "app.py")
    assert "aktarıldı" in collab.apply_last(store, repo)


def test_autonomous_respects_read_only_switch(bus, events, repo):
    def switch(request):
        store.put("access", "oku")  # user runs /izin oku while the reviewer works
        return APPROVE(request)
    team, store = make_team(bus, repo, [PLAN, switch], [write("f.py", "1\n")])
    result = collab.Duo(team, bus, store, repo, auto_apply=True).run("g")
    assert result.status == "approved" and not (repo / "f.py").exists()


def test_stop_records_stopped_status(bus, repo):
    def stop(request):
        raise Stopped()
    team, store = make_team(bus, repo, [PLAN], [stop])
    with pytest.raises(Stopped):
        collab.Duo(team, bus, store, repo).run("g")
    assert collab.last_run(store)["status"] == "stopped"


def test_change_after_review_invalidates_approval(bus, repo):
    def sneaky(request):
        (request.cwd / "late.py").write_text("x\n", encoding="utf-8")
        return APPROVE(request)
    team, store = make_team(bus, repo, [PLAN, sneaky], [write("f.py", "1\n")])
    with pytest.raises(RuntimeError, match="incelemeden sonra"):
        collab.Duo(team, bus, store, repo).run("g")
    assert collab.last_run(store)["status"] == "failed"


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


def test_huge_diff_fails_closed_without_paying_for_review(bus, repo, monkeypatch):
    monkeypatch.setattr(collab, "MAX_DIFF", 400)
    monkeypatch.setattr(collab, "MAX_CHUNKS", 2)

    def big(request):
        for n in range(6):
            (request.cwd / f"m{n}.py").write_text("\n".join(f"v{i} = {i}" for i in range(40)), encoding="utf-8")
        return "ok"
    team, store = make_team(bus, repo, [PLAN], [big])
    assert collab.Duo(team, bus, store, repo).run("g").status == "needs-attention"
    assert len(team.providers["Claude"].requests) == 1  # only the plan; no review calls


def test_large_diff_is_reviewed_in_chunks(bus, repo, monkeypatch):
    monkeypatch.setattr(collab, "MAX_DIFF", 400)
    monkeypatch.setattr(collab, "MAX_CHUNKS", 50)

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
    with pytest.raises(ProviderError):  # exit 0 but the turn never completed
        script_codex([message], 0).run(Request("p", cwd=tmp_path), bus.stream("Codex"), Jobs())
    ok = [{"type": "error", "message": "Reconnecting 1/5"}, message, {"type": "turn.completed", "usage": {}}]
    assert script_codex(ok, 0).run(Request("p", cwd=tmp_path), bus.stream("Codex"), Jobs()).text == "Başlıyorum"


def script_claude(lines, code):
    body = "import sys,json\nfor l in %r: print(json.dumps(l))\nsys.exit(%d)" % (lines, code)
    provider = claude.Claude(exe=sys.executable)
    provider.args = lambda request: [sys.executable, "-c", body]
    return provider


def test_claude_failures(bus, tmp_path):
    result = {"type": "result", "result": "tamam", "usage": {}}
    with pytest.raises(ProviderError):  # non-zero exit after a result event
        script_claude([result], 1).run(Request("p", cwd=tmp_path), bus.stream("Claude"), Jobs())
    with pytest.raises(ProviderError):  # exit 0 without a result event
        script_claude([{"type": "system"}], 0).run(Request("p", cwd=tmp_path), bus.stream("Claude"), Jobs())
    assert script_claude([result], 0).run(Request("p", cwd=tmp_path), bus.stream("Claude"), Jobs()).text == "tamam"


def test_jobs_run_keeps_only_the_tail(tmp_path):
    result = Jobs().run("T", [sys.executable, "-c", "for i in range(100): print(i)"], cwd=tmp_path, keep=5)
    assert result.stdout.split() == ["95", "96", "97", "98", "99"]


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
        self.rfile.read(int(self.headers["Content-Length"]))
        if self.server.body:
            self.send_response(200)
            if self.protocol_version == "HTTP/1.1":
                self.send_header("Content-Length", "100000")
            self.end_headers()
            self.wfile.write(b'data: {"choices": [{"delta": {"content": "ilk"}}]}\npartial')
            self.wfile.flush()
        self.server.ready.set()
        self.connection.settimeout(3)
        try:
            if self.connection.recv(1) == b"":
                self.server.disconnected.set()
        except ConnectionResetError:
            self.server.disconnected.set()


@pytest.mark.parametrize("body", [False, True], ids=["before-headers", "mid-body"])
@pytest.mark.parametrize("protocol", ["HTTP/1.0", "HTTP/1.1"])
def test_local_model_stops_while_server_stalls(bus, monkeypatch, body, protocol):
    handler = type("Stalled", (_Stalled,), {"protocol_version": protocol})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.body = body
    server.ready = threading.Event()
    server.disconnected = threading.Event()
    serving = threading.Thread(target=server.serve_forever, daemon=True)
    serving.start()
    monkeypatch.setattr(local, "STUDIO", f"http://127.0.0.1:{server.server_port}/v1/")
    jobs = Jobs()
    outcome = []

    def consume():
        try:
            local.Local().run(Request("x", cwd=".", model="LM/m"), bus.stream("Yerel"), jobs)
        except BaseException as exc:
            outcome.append(exc)

    caller = threading.Thread(target=consume, daemon=True)
    caller.start()
    try:
        assert server.ready.wait(3)
        readers = [t for t in threading.enumerate() if t.name == "obliterated-local-reader"]
        assert len(readers) == 1
        started = time.monotonic()
        jobs.cancel()
        caller.join(timeout=1)
        assert not caller.is_alive() and len(outcome) == 1 and isinstance(outcome[0], Stopped)
        assert server.disconnected.wait(1), "the server must observe prompt socket closure"
        readers[0].join(timeout=1)
        assert not readers[0].is_alive(), "the HTTP reader must terminate after cancellation"
        assert time.monotonic() - started < 2
    finally:
        jobs.cancel()
        caller.join(timeout=2)
        server.shutdown()
        server.server_close()
        serving.join(timeout=1)


def test_codex_runs_tests_after_claude_changes(bus, repo):
    plan = reply({"goal": "doc", "tests": ["python -m pytest -q"],
                  "tasks": [{"id": "T1", "owner": "Claude", "title": "doküman", "files": ["DOC.md"]}]})
    team, store = make_team(bus, repo, [plan, write("DOC.md", "# d\n")],
                            [validation("python -m pytest -q"), APPROVE])
    assert collab.Duo(team, bus, store, repo).run("doc").status == "approved"
    test_call, review_call = team.providers["Codex"].requests
    assert not test_call.readonly and "python -m pytest -q" in test_call.prompt
    assert '"exit_code": 0' in review_call.prompt  # the reviewer sees the test result
    assert "Codex runs the tests" in team.providers["Claude"].requests[1].prompt


def test_validation_waits_for_late_concurrent_claude_edit(bus, repo):
    tested = threading.Event()
    order = []
    plan = reply({"goal": "g", "tests": ["python -m pytest -q"], "tasks": [
        {"id": "T1", "owner": "Codex", "title": "code", "files": ["f.py"]},
        {"id": "T2", "owner": "Claude", "title": "docs", "files": ["DOC.md"]}]})

    def build(request):
        write("f.py", "x = 1\n")(request)
        order.append("build tests")
        tested.set()
        return "build tests passed"

    def late_edit(request):
        assert tested.wait(3)
        order.append("Claude edit")
        return write("DOC.md", "final docs\n")(request)

    def verify(request):
        assert (request.cwd / "DOC.md").read_text() == "final docs\n"
        order.append("validation")
        return validation("python -m pytest -q")(request)

    team, store = make_team(bus, repo, [plan, late_edit, APPROVE], [build, verify, APPROVE])
    assert collab.Duo(team, bus, store, repo).run("g").status == "approved"
    assert order == ["build tests", "Claude edit", "validation"]
    record = collab.last_run(store)
    assert record["validation"]["state"] == "passed" and record["validation"]["tree"] == record["tree"]


def test_validation_repeats_after_claude_only_fix(bus, repo):
    plan = reply({"goal": "g", "tests": ["python -m pytest -q"], "tasks": [
        {"id": "T1", "owner": "Codex", "title": "code", "files": ["f.py"]}]})
    reject = reply({"approved": False, "summary": "docs missing", "issues": [
        {"owner": "Claude", "severity": "medium", "file": "DOC.md", "detail": "add docs"}]})

    def verify_final(request):
        assert (request.cwd / "DOC.md").read_text() == "fixed docs\n"
        return validation("python -m pytest -q")(request)

    team, store = make_team(bus, repo, [plan, reject, write("DOC.md", "fixed docs\n"), APPROVE],
                            [write("f.py", "x = 1\n"), verify_final])
    assert collab.Duo(team, bus, store, repo).run("g").status == "approved"
    assert len(team.providers["Codex"].requests) == 2  # build, then tests only after Claude's fix
    assert "Codex runs the tests" in team.providers["Claude"].requests[2].prompt


@pytest.mark.parametrize("report", [
    {"tests": [{"command": "test one", "exit_code": 1}, {"command": "test two", "exit_code": 0}]},
    {"tests": [{"command": "test one", "exit_code": 0}, {"command": "test two", "exit_code": 2}]},
])
def test_failed_tests_block_approval(bus, repo, report):
    plan = reply({"goal": "g", "tests": ["test one", "test two"], "tasks": [
        {"id": "T1", "owner": "Claude", "title": "code", "files": ["f.py"]}]})
    team, store = make_team(bus, repo, [plan, write("f.py", "x = 1\n")], [reply(report), APPROVE])
    result = collab.Duo(team, bus, store, repo, max_rounds=0, auto_apply=True).run("g")
    assert result.status == "needs-attention" and not (repo / "f.py").exists()
    assert collab.last_run(store)["validation"]["state"] == "failed"


@pytest.mark.parametrize("report", [
    "tests passed",  # prose alone cannot establish that every planned command ran
    {},
    {"tests": []},
    {"tests": [{"command": "test one", "exit_code": 0}]},
    {"tests": [{"command": "test one", "exit_code": None}, {"command": "test two", "exit_code": 0}]},
])
def test_unverified_tests_warn_and_block_only_autoapply(bus, repo, report):
    """The Windows Codex sandbox often cannot start interpreters: that must not burn fix rounds,
    but an autonomous run must not transfer unverified work either."""
    plan = reply({"goal": "g", "tests": ["test one", "test two"], "tasks": [
        {"id": "T1", "owner": "Claude", "title": "code", "files": ["f.py"]}]})
    response = (lambda r: report) if isinstance(report, str) else reply(report)
    team, store = make_team(bus, repo, [plan, write("f.py", "x = 1\n")], [response, APPROVE])
    result = collab.Duo(team, bus, store, repo, max_rounds=0, auto_apply=True).run("g")
    assert result.status == "approved" and not (repo / "f.py").exists()
    assert collab.last_run(store)["validation"]["state"] == "unverified"
    assert "aktarıldı" in collab.apply_last(store, repo)  # the user can still transfer it by hand


def test_failed_validation_gets_a_fix_and_fresh_validation(bus, repo):
    plan = reply({"goal": "g", "tests": ["python f.py"], "tasks": [
        {"id": "T1", "owner": "Claude", "title": "code", "files": ["f.py"]}]})
    team, store = make_team(bus, repo, [plan, write("f.py", "broken\n")], [
        validation("python f.py", exit_code=1), APPROVE,
        write("f.py", "print('fixed')\n"), validation("python f.py"), APPROVE])
    assert collab.Duo(team, bus, store, repo).run("g").status == "approved"
    assert "tests failed" in team.providers["Codex"].requests[2].prompt  # the fix request carries the failure
    record = collab.last_run(store)
    assert record["validation"]["state"] == "passed" and record["validation"]["tree"] == record["tree"]


def test_changes_during_validation_invalidate_the_result(bus, repo):
    plan = reply({"goal": "g", "tests": ["python f.py"], "tasks": [
        {"id": "T1", "owner": "Claude", "title": "code", "files": ["f.py"]}]})

    def edit_after_tests(request):
        write("f.py", "changed after tests\n")(request)
        return validation("python f.py")(request)

    team, store = make_team(bus, repo, [plan, write("f.py", "x = 1\n")], [edit_after_tests, APPROVE])
    collab.Duo(team, bus, store, repo, max_rounds=0, auto_apply=True).run("g")
    assert collab.last_run(store)["validation"]["state"] == "unverified" and not (repo / "f.py").exists()


def test_unavailable_validator_cannot_approve(bus, repo):
    plan = reply({"goal": "g", "tests": ["python f.py"], "tasks": [
        {"id": "T1", "owner": "Claude", "title": "code", "files": ["f.py"]}]})
    team, store = make_team(bus, repo, [plan, write("f.py", "x = 1\n")], [])
    with pytest.raises(ProviderError):
        collab.Duo(team, bus, store, repo, auto_apply=True).run("g")
    assert collab.last_run(store)["status"] == "failed" and not (repo / "f.py").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="case-insensitive filesystem")
def test_apply_allows_case_only_rename(bus, repo):
    def rename(request):
        git(request.cwd, "mv", "app.py", "App.py")
        return "yeniden adlandırdım"
    team, store = make_team(bus, repo, [PLAN, APPROVE], [rename])
    collab.Duo(team, bus, store, repo).run("g")
    assert "aktarıldı" in collab.apply_last(store, repo)


def test_claude_never_loads_mcp_or_hooks():
    for lean in (True, False):
        for readonly in (True, False):
            args = claude.Claude(exe="claude.exe").args(Request("p", cwd=".", lean=lean, readonly=readonly))
            assert "--strict-mcp-config" in args and "disableAllHooks" in args[args.index("--settings") + 1]
            assert args[args.index("--disallowedTools") + 1] == "mcp__*"


def test_local_model_explains_long_waits(bus, events, monkeypatch):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Stalled)
    server.body, server.ready, server.disconnected = False, threading.Event(), threading.Event()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(local, "STUDIO", f"http://127.0.0.1:{server.server_port}/v1/")
    monkeypatch.setattr(local, "WAIT_NOTES", ((0.2, "yükleniyor"), (0.4, "GPU belleği dolu olabilir")))
    jobs = Jobs()
    threading.Timer(0.9, jobs.cancel).start()
    try:
        with pytest.raises(Stopped):
            local.Local().run(Request("x", cwd=".", model="LM/m"), bus.stream("Yerel"), jobs)
    finally:
        server.shutdown()
    notes = [e.body for e in events if e.kind == "stream.tool"]
    assert notes == ["yükleniyor", "GPU belleği dolu olabilir"]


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


@pytest.mark.parametrize("command", ["/terminal dir", "/duo yaz", "/otonom yaz", "/uygula"])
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
