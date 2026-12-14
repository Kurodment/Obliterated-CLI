import sqlite3
import threading
import time

from conftest import FakeProvider

from obliterated import config
from obliterated.controller import Controller
from obliterated.router import Router
from obliterated.store import Store
from obliterated.team import Team


def wait_idle(controller, timeout=10):
    deadline = time.time() + timeout
    while controller.busy and time.time() < deadline:
        time.sleep(0.02)
    assert not controller.busy


def fake_team_factory(scripts):
    def factory(bus, store, project):
        providers = {name: FakeProvider(name, script) for name, script in scripts.items()}
        return Team(bus, store, project, providers)
    return factory


def messages(events, actor=None):
    return [e for e in events if e.kind in ("message", "stream.end") and (actor is None or e.actor == actor)]


def test_single_agent_and_history(bus, events, repo):
    c = Controller(bus, repo, fake_team_factory({"Claude": [lambda r: "Merhaba"], "Codex": [], "Yerel": []}))
    c.submit("@claude selam")
    wait_idle(c)
    assert messages(events, "Claude")[-1].body == "Merhaba"
    assert [row[0] for row in c.store.recent()] == ["Sen", "Claude"]
    req = c.team.providers["Claude"].requests[0]
    assert "Obliterated" in req.system and "selam" in req.prompt  # persona on by default


def test_settings_commands(bus, events, repo):
    c = Controller(bus, repo, fake_team_factory({"Claude": [], "Codex": [], "Yerel": []}))
    c.submit("/persona kapa")
    c.submit("/tur 4")
    c.submit("/ayar yerel ctx 16384")
    c.submit("/ayar codex gpt-5")
    c.submit("/yönlendir aç")  # no local model yet → warning
    assert c.store.get("persona") == "kapa" and c.store.get("rounds") == "4"
    assert c.store.get("local_ctx") == "16384" and c.store.get("model_Codex") == "gpt-5"
    assert messages(events, "Uyarı")[-1].body.startswith("Önce /model")
    c.submit("/olmayan")
    assert "Komut bulunamadı" in messages(events, "Uyarı")[-1].body


def test_queue_while_busy_and_stop(bus, events, repo):
    gate = threading.Event()

    def slow(request):
        gate.wait(5)
        return "bitti"
    c = Controller(bus, repo, fake_team_factory({"Claude": [], "Codex": [slow, lambda r: "ikinci"], "Yerel": []}))
    c.submit("@codex bir")
    c.submit("iki")  # queued to the running channel
    assert list(c.pending) == ["/codex iki"]
    gate.set()
    wait_idle(c)
    time.sleep(0.2)
    wait_idle(c)
    assert [m.body for m in messages(events, "Codex")] == ["bitti", "ikinci"]


def test_router_disabled_by_default(repo):
    store = Store(repo)
    assert Router(store, None).classify("herhangi") is None


def test_router_routes_to_local(bus, events, repo):
    scripts = {"Claude": [], "Codex": [], "Yerel": [lambda r: "yerelden selam"]}
    c = Controller(bus, repo, fake_team_factory(scripts))
    c.store.put("local", "m:latest")
    c.submit("/yönlendir aç")

    class Classifier:
        def complete(self, model, prompt, jobs, system=""):
            assert "sınıflandır" in prompt
            return '{"route": "yerel", "reason": "sohbet"}'
    c.router.local = Classifier()
    c.submit("/duo nasılsın")
    wait_idle(c)
    assert messages(events, "Yerel")[-1].body == "yerelden selam"
    assert any("Yönlendirme • yerel" in m.body for m in messages(events, "Sistem"))


def test_v1_database_is_migrated(tmp_path):
    path = tmp_path / "old.sqlite3"
    with sqlite3.connect(path) as db:
        db.executescript("""CREATE TABLE usage(project TEXT,actor TEXT,input INTEGER,output INTEGER);
                            INSERT INTO usage VALUES('x','Claude',5,6);""")
    store = Store(tmp_path, path=path)
    store.meter("Codex", {"input_tokens": 1, "output_tokens": 2}, 0.5)
    assert "Codex" in store.stats()


def test_demo_project_created():
    from obliterated.controller import initial_project
    assert (initial_project() / ".git").exists()
    assert str(config.DATA) in str(config.DEMO)
