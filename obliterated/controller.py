"""Command routing and job control, independent of the UI.

The UI only calls `submit(line)` and renders bus events. UI-only effects (clear the feed,
change the selected mode, exit, open the folder picker) are published as "ui" events.
"""
from __future__ import annotations

import json
import subprocess
import threading
import time
from collections import deque
from pathlib import Path

from . import VERSION, collab, config, mcp, tools
from .bus import Bus, Event
from .procs import Stopped, git
from .providers import local
from .router import Router
from .store import Store
from .team import Team, selected_mcp

MODES = {"duo": "Duo", "paralel": "Paralel", "claude": "Claude", "codex": "Codex", "yerel": "Yerel"}
LOGGED = ("Sen", "Claude", "Codex", "Yerel", "Uyarı")

COMMANDS = {
    "/duo": "Claude planlar ve böler • Codex uygular • çapraz inceleme ve düzeltme",
    "/paralel": "İki ajan aynı anda inceler, sonra birbirini değerlendirir",
    "/claude": "Tek ajan: Claude Code  (@claude metin de olur; DUO sürerken @claude/@codex/@ekip not iletir)",
    "/codex": "Tek ajan: Codex  (@codex metin de olur)",
    "/yerel": "Yerel model sohbeti",
    "/otonom": "DUO + 3 düzeltme turu + onaylanınca otomatik aktarım",
    "/fark": "Son DUO çalışmasının farkı",
    "/uygula": "Son DUO dalını projeye aktar",
    "/kaydet": "Projedeki değişiklikleri commit'le • /kaydet mesaj • /kaydet otomatik aç|kapa",
    "/temizlik": "Eski DUO çalışma kopyalarını ve dallarını sil",
    "/bütçe": "Görev başına Claude harcama sınırı • /bütçe 0.50 • /bütçe kapa",
    "/testler": "DUO testlerini Obliterated kendisi çalıştırsın (izinli komutlar) • /testler aç|kapa",
    "/pano": "Ajanlar arası mesaj panosu",
    "/durdur": "Hepsini durdur • /durdur codex yalnız bir ajanı",
    "/kuyruk": "Sıradaki mesajlar • /kuyruk sil",
    "/proje": "Git projesi seç • /proje C:\\yol",
    "/model": "Ollama modelleri • /model 1",
    "/studio": "LM Studio modelleri • /studio 1",
    "/persona": "Obliterated üslubu • /persona aç|kapa",
    "/yönlendir": "Yerel modelle sınıflandırma/özet • /yönlendir aç|kapa • /yönlendir yerel aç|kapa",
    "/tasarruf": "Claude çağrılarında MCP/genel ayarları atla (~18x ucuz) • /tasarruf aç|kapa",
    "/tur": "DUO en fazla düzeltme turu • /tur 2",
    "/rol": "Ajan uzmanlığı • /rol codex test mühendisi",
    "/ayar": "Model • /ayar claude opus • /ayar codex efor medium • /ayar yerel ctx otomatik|8192 • varsayılan",
    "/izin": "Ajan erişimi • /izin oku|yaz",
    "/not": "Proje notu (her göreve eklenir) • /not sil",
    "/oku": "Projedeki dosyayı göster",
    "/git": "Git durumu",
    "/terminal": "PowerShell komutu çalıştır",
    "/web": "Codex ile canlı web araması",
    "/panel": "Ayarlar, kuyruk ve token kullanımı",
    "/araçlar": "MCP ve eklenti yapılandırması",
    "/mcp": "Ajanlara MCP sunucusu aç • /mcp • /mcp Roblox_Studio codex|claude|ikisi • /mcp Roblox_Studio kapa",
    "/geçmiş": "Oturumlar",
    "/devam": "Oturuma dön • /devam 3",
    "/yeni": "Yeni oturum",
    "/temizle": "Ekranı ve kısa bağlamı temizle",
    "/demo": "Örnek ajan diyaloğu (simülasyon)",
    "/sürüm": "Sürüm bilgisi",
    "/yardım": "Komutlar",
    "/çık": "Kapat",
}
ALIASES = {"/help": "/yardım", "/?": "/yardım", "/quit": "/çık", "/exit": "/çık", "/ortak": "/duo"}
INSTANT = {"/kuyruk", "/durdur", "/panel", "/pano", "/yardım", "/sürüm", "/araçlar", "/geçmiş", "/not", "/rol",
           "/ayar", "/izin", "/persona", "/yönlendir", "/tur", "/oku", "/fark", "/tasarruf", "/bütçe", "/testler", "/mcp"}
LIVE = {"claude": ("Claude",), "codex": ("Codex",), "ekip": ("Claude", "Codex")}


def tools_info() -> str:
    import tomllib
    entries = []
    codex = Path.home() / ".codex/config.toml"
    claude = Path.home() / ".claude.json"
    try:
        if codex.exists():
            data = tomllib.loads(codex.read_text(encoding="utf-8"))
            entries.append("Codex MCP • " + (", ".join(k for k, v in data.get("mcp_servers", {}).items()
                                                       if v.get("enabled", True)) or "yok"))
        if claude.exists():
            entries.append("Claude MCP • " + (", ".join(json.loads(claude.read_text(encoding="utf-8"))
                                                        .get("mcpServers", {})) or "yok"))
    except (OSError, ValueError) as exc:
        entries.append(f"Yapılandırma okunamadı: {exc}")
    return "\n".join(entries) or "Yapılandırma bulunamadı."


class Controller:
    def __init__(self, bus: Bus, project: Path, team_factory=Team) -> None:
        self.bus = bus
        self.team_factory = team_factory
        self.mode = "duo"
        self.busy = False
        self.channel: str | None = None
        self.phase = ""
        self.started = 0.0
        self.pending: deque[str] = deque(maxlen=40)
        self.context: list[str] = []
        self.local_history: list[dict] = []
        self.restoring = False
        self.lock = threading.RLock()  # input from the UI and the queue drain from the worker never interleave
        bus.subscribe(self._record)
        self.set_project(project)

    # ------------------------------------------------------------------ state
    def set_project(self, project: Path) -> None:
        self.project = Path(project).resolve()
        self.store = Store(self.project)
        self.team = self.team_factory(self.bus, self.store, self.project)
        self.router = Router(self.store, self.team.jobs)
        config.ensure_data()
        (config.DATA / "project.txt").write_text(str(self.project), encoding="utf-8")
        self.bus.publish(Event("ui", body="project", meta={"name": self.project_name()}))
        self.restore()

    def project_name(self) -> str:
        return "Deneme projesi" if self.project == config.DEMO.resolve() else self.project.name

    def restore(self) -> None:
        self.context.clear()
        self.local_history.clear()
        self.bus.publish(Event("ui", body="clear"))
        self.restoring = True
        try:
            for actor, body, label, channel, stamp in self.store.recent():
                self.bus.publish(Event("message", actor, body, label, meta={"restored": True, "time": stamp}))
                if channel == "yerel" and actor in ("Sen", "Yerel"):
                    self.local_history.append({"role": "user" if actor == "Sen" else "assistant", "content": body})
                elif actor in ("Sen", "Claude", "Codex"):
                    self.context.append(actor + ": " + body[:1800])
            for sender, to, topic, body, stamp, _run in self.store.board(12):
                self.bus.publish(Event("board", sender, body, topic,
                                       meta={"sender": sender, "to": to, "topic": topic, "restored": True}))
        finally:
            self.restoring = False

    def _record(self, event: Event) -> None:
        if self.restoring or event.meta.get("restored"):
            return
        if event.kind == "message" and event.actor in LOGGED and self.channel:
            self.store.log(event.actor, event.body, event.label, self.channel)
        elif event.kind == "stream.end" and event.actor in LOGGED and self.channel and event.body.strip():
            self.store.log(event.actor, event.body, event.label, self.channel)
        elif event.kind == "phase":
            self.phase = event.body

    # ------------------------------------------------------------------ input
    def submit(self, line: str) -> None:
        line = line.strip()
        if not line:
            return
        with self.lock:
            try:
                self.route(line)
            except Exception as exc:
                self.bus.say("Uyarı", str(exc) or type(exc).__name__)

    def route(self, line: str) -> None:
        first, _, rest = line.partition(" ")
        key = ALIASES.get(first.lower(), first.lower())
        arg = rest.strip()
        if key.startswith("@"):
            key = "/" + key[1:]
        if self.busy and first.startswith("@") and key[1:] in LIVE and arg and self.channel in ("duo", "paralel"):
            return self.intervene(LIVE[key[1:]], arg)
        if self.busy and key == "/kaydet" and arg.startswith("otomatik"):
            return self.settings(key, arg)
        if self.busy and key not in INSTANT:
            if key.startswith("/") and key[1:] not in MODES and key not in ("/otonom", "/web", "/terminal"):
                self.bus.notify("Görev sürüyor. /durdur veya /kuyruk kullan.")
                return
            if len(self.pending) == self.pending.maxlen:
                self.bus.notify("Kuyruk dolu.")
                return
            self.pending.append(line if first.startswith(("@", "/")) else f"/{self.channel or self.mode} {line}")
            self.bus.notify(f"Sıraya alındı • {len(self.pending)}")
            return
        handler = {
            "/kuyruk": self.cmd_queue, "/durdur": self.cmd_stop, "/yardım": self.cmd_help, "/": self.cmd_help,
            "/çık": lambda a: self.bus.publish(Event("ui", body="exit")),
            "/demo": lambda a: self.demo(), "/proje": self.cmd_project,
            "/yeni": lambda a: (self.store.new(), self.restore()),
            "/temizle": lambda a: (self.store.new(), self.restore()),
            "/devam": lambda a: (self.store.select(a), self.restore()),
        }.get(key)
        if handler:
            handler(arg)
            return
        if key in ("/geçmiş", "/panel", "/pano", "/araçlar", "/not", "/rol", "/ayar", "/izin", "/sürüm",
                   "/persona", "/yönlendir", "/tur", "/tasarruf", "/bütçe", "/testler", "/mcp") or (
                key == "/kaydet" and arg.startswith("otomatik")):
            self.settings(key, arg)
            return
        if key in ("/oku", "/fark"):
            self.instant_tool(key, arg)
            return
        mode = self.mode
        if key[1:] in MODES and first.startswith(("/", "@")):
            mode = key[1:]
            if not arg:
                self.select_mode(mode)
                return
            line = arg
        elif key in ("/otonom", "/web", "/terminal", "/model", "/studio", "/git", "/uygula", "/kaydet", "/temizlik"):
            mode, line = key, arg
            if key in ("/otonom", "/web", "/terminal") and not line:
                raise ValueError(f"{key} komutundan sonra ne yapılacağını yaz.")
        elif key.startswith("/"):
            raise ValueError("Komut bulunamadı. /yardım ile komutları aç.")
        elif mode == "duo" and is_question(line):
            mode = "/soru"  # a short question in the default mode must not start a whole DUO run
        self.start(mode, line)

    def intervene(self, actors: tuple[str, ...], note: str) -> None:
        """A note for a running DUO/parallel task: delivered at the start of each named agent's next turn."""
        for actor in actors:
            self.team.intervene(actor, note)
            self.bus.board("Sen", actor, "müdahale", note)
        self.bus.notify(f"Not iletildi • {' ve '.join(actors)} bir sonraki adımında görecek.")

    def select_mode(self, mode: str) -> None:
        if self.busy:
            return
        self.mode = mode
        self.bus.publish(Event("ui", body="mode", meta={"mode": mode}))

    # ------------------------------------------------------------------ jobs
    def start(self, mode: str, line: str) -> None:
        self.channel = {"/otonom": "duo", "/web": "codex", "/soru": "claude"}.get(mode, mode if mode in MODES else None)
        self.team.reset()
        self.busy = True
        self.started = time.monotonic()
        self.phase = MODES.get(mode, mode.lstrip("/").title())
        self.bus.publish(Event("ui", body="busy", meta={"busy": True}))
        if line:
            self.bus.say("Sen", line, self.phase)
        threading.Thread(target=self.execute, args=(mode, line), daemon=True).start()

    def finish(self) -> None:
        with self.lock:  # nothing typed in the UI can start between "idle" and the next queued line
            left = self.team.undelivered()
            if left:
                self.bus.say("Uyarı", "Görev bitti, şu notlar iletilemedi:\n" +
                             "\n".join(f"{a}: {n}" for a, notes in left.items() for n in notes), "Müdahale")
            self.busy = False
            self.channel = None
            self.bus.publish(Event("ui", body="busy", meta={"busy": False}))
            if self.pending and self.team.jobs.stop.is_set():
                self.pending.clear()
            if self.pending:
                self.submit(self.pending.popleft())

    def task_text(self, line: str) -> str:
        context = self.router.compress(self.context) if self.context else ""
        text = (f"Context from the earlier conversation:\n{context}\n\n" if context else "") + "User request: " + line
        note = self.store.get("note")
        return ("Project note from the user: " + note + "\n" + text) if note else text

    def execute(self, mode: str, line: str) -> None:
        try:
            self._execute(mode, line)
        except Stopped:
            self.bus.say("Sistem", "Durduruldu.")
        except Exception as exc:
            self.bus.say("Uyarı", str(exc) or type(exc).__name__)
        finally:
            for actor in ("Claude", "Codex", "Yerel"):
                self.bus.agent(actor, "hazır")
            self.finish()

    def _execute(self, mode: str, line: str) -> None:
        team = self.team
        if mode in ("/model", "/studio"):
            return self.pick_local(mode, line)
        if mode == "/git":
            return self.bus.say("Sistem", tools.git_status(team.jobs, self.project), "/git")
        if mode == "/terminal":
            if self.store.get("access") == "oku":
                raise ValueError("Salt okunur moddasın. /izin yaz ile aç.")
            return self.bus.say("Sistem", tools.shell(team.jobs, self.project, line), "/terminal")
        if mode == "/soru":
            reply = team.ask("Claude", self.task_text(line), readonly=True, label="Soru (DUO başlatılmadı)")
            self.context += ["Sen: " + line[:1800], "Claude: " + reply.text[:1800]]
            return
        if mode == "/web":
            team.ask("Codex", "Search the web, summarize briefly and give the source links. Topic: " + line,
                     readonly=True, web=True, label="Web")
            return
        if mode == "/temizlik":
            return self.bus.say("Sistem", collab.cleanup(self.store, self.project), "Temizlik")
        if mode == "/kaydet":
            if self.store.get("access") == "oku":
                raise ValueError("Salt okunur modda commit yapılmaz.")
            return self.bus.say("Sistem", collab.commit_project(self.project, line or collab.default_message(self.store)),
                                "Kayıt")
        if mode == "/uygula":
            if self.store.get("access") == "oku":
                raise ValueError("Salt okunur modda değişiklik aktarılamaz.")
            return self.bus.say("Sistem", collab.apply_last(self.store, self.project), "Aktarım")
        readonly = False
        if mode == "duo" and self.router.enabled:
            self.bus.phase("Yerel model yönlendiriyor")
            route = self.router.classify(line)
            if route and route.target != "duo":
                note = "  (salt okunur: proje dosyaları değişmez)" if route.target in ("claude", "codex") else ""
                self.bus.say("Sistem", f"Yönlendirme • {route.target}  {route.reason}{note}", "Yerel yönlendirici")
                mode = route.target
                readonly = True  # a classifier must never turn a DUO request into direct writes to the checkout
            elif self.router.failed:
                self.bus.say("Uyarı", "Yerel model yanıt vermedi; yönlendirme atlandı.")
                self.router.failed = False
        if mode == "yerel":
            history = list(self.local_history)
            reply = team.ask("Yerel", line, history=history, label=team.local_model())
            self.local_history = history + [{"role": "user", "content": line},
                                            {"role": "assistant", "content": reply.text}]
            return
        task = self.task_text(line)
        self.context.append("Sen: " + line[:1800])
        if mode in ("duo", "/otonom"):
            if self.store.get("access") == "oku":
                raise ValueError("Salt okunur modda /paralel kullan. Geliştirme için /izin yaz.")
            rounds = int(self.store.get("rounds", "2") or 2)
            duo = collab.Duo(team, self.bus, self.store, self.project,
                             max_rounds=max(rounds, 3) if mode == "/otonom" else rounds, auto_apply=mode == "/otonom")
            result = duo.run(task)
            mcp_note = ("Hiç dosya değişmedi. MCP ile yapılan işler (ör. Studio'daki değişiklikler) farkta görünmez; "
                        "sonuç yukarıdaki ajan raporlarında, değişikliği Studio'da kontrol et.")
            text = {"approved": "Ekip onayladı. /fark ile incele, /uygula ile projeye aktar.",
                    "applied": "Ekip onayladı ve değişiklikler projeye aktarıldı.",
                    "needs-attention": "Düzeltme turları bitti, açık sorun kaldı. /fark ile bak; istersen /uygula.",
                    "empty": mcp_note if any(team.mcp_for(a) for a in ("Claude", "Codex"))
                    else "Hiç dosya değişmedi."}.get(result.status, result.status)
            self.bus.say("Sistem", text + (f"\n{result.summary}" if result.summary else ""), "DUO sonucu")
            self.context.append(f"DUO sonucu: {result.status} {result.summary[:600]}")
        elif mode == "paralel":
            for actor, body in collab.parallel(team, self.bus, self.store, task).items():
                self.context.append(actor + ": " + body[:1800])
        else:
            actor = MODES[mode]
            reply = team.ask(actor, task, readonly=readonly)
            self.context.append(actor + ": " + reply.text[:1800])

    def pick_local(self, mode: str, line: str) -> None:
        studio = mode == "/studio"
        try:
            names = local.studio_models() if studio else local.ollama_models()
        except Exception as exc:
            if studio:
                raise
            names = local.installed()
            if names and not line:
                self.bus.say("Sistem", f"Ollama kapalı ({exc}). Seçilen model ilk mesajda Ollama başlatılarak çalışır.",
                             "Ollama")
        if not names:
            raise ValueError("Yerel model bulunamadı.")
        if not line:
            listing = "\n".join(f"{n}  {name}" for n, name in enumerate(names, 1))
            self.bus.say("Sistem", f"{listing}\n{mode} 1 ile seç.", "Yerel modeller")
            return
        if line.isdecimal() and 1 <= int(line) <= len(names):
            line = names[int(line) - 1]
        if line not in names:
            raise ValueError(f"Geçersiz seçim. {mode} ile listeyi aç.")
        self.store.put("local", line)
        self.local_history.clear()
        self.bus.say("Yerel", line, "Model seçildi")
        self.mode = "yerel"
        self.bus.publish(Event("ui", body="mode", meta={"mode": "yerel"}))

    # ------------------------------------------------------------------ commands
    def cmd_help(self, arg: str) -> None:
        self.bus.say("Sistem", "\n".join(f"{k:12} {v}" for k, v in COMMANDS.items()), "Komutlar")

    def cmd_queue(self, arg: str) -> None:
        if arg == "sil":
            self.pending.clear()
        self.bus.say("Sistem", "\n".join(self.pending) or "Kuyruk boş.", "Kuyruk")

    def cmd_stop(self, arg: str) -> None:
        if not self.busy:
            self.bus.notify("Çalışan görev yok.")
            return
        actor = arg.strip().title() or None
        if actor and actor not in ("Claude", "Codex", "Yerel"):
            raise ValueError("/durdur, /durdur claude, /durdur codex veya /durdur yerel")
        threading.Thread(target=self.team.jobs.cancel, args=(actor,), daemon=True).start()
        self.bus.say("Sistem", f"{actor or 'Tüm ajanlar'} için durdurma istendi.")

    def cmd_project(self, arg: str) -> None:
        if self.busy:
            raise ValueError("Görev sürerken proje değiştirilemez.")
        if arg:
            self.set_project(root_for(Path(arg.strip('"')).expanduser()))
            return
        self.bus.publish(Event("ui", body="pick"))  # the UI opens the picker off the main thread

    def instant_tool(self, key: str, arg: str) -> None:
        if key == "/oku":
            self.bus.say("Sistem", tools.read_file(self.project, arg), arg)
            return
        record = collab.last_run(self.store)
        if record and record.get("diff") and Path(record["diff"]).exists():
            text = Path(record["diff"]).read_text(encoding="utf-8", errors="replace")
            self.bus.say("Sistem", text[:24000] or "Fark boş.", f"Fark • {record['run']} • {record.get('status')}")
        elif record and Path(record.get("worktree", "")).exists():
            self.bus.say("Sistem", git(Path(record["worktree"]), "diff", "--stat", "HEAD") or "Henüz fark yok.",
                         f"Fark • {record['run']} (sürüyor)")
        else:
            self.bus.say("Sistem", "Henüz DUO çalışması yok.")

    def settings(self, key: str, arg: str) -> None:
        store = self.store
        if key == "/geçmiş":
            text = store.sessions()
        elif key == "/sürüm":
            text = f"Obliterated CLI {VERSION}"
        elif key == "/araçlar":
            text = tools_info()
        elif key == "/not":
            if arg:
                store.put("note", "" if arg == "sil" else arg)
            text = store.get("note") or "Proje notu boş. Not her göreve eklenir."
        elif key == "/izin":
            if arg:
                if arg not in ("oku", "yaz"):
                    raise ValueError("/izin oku veya /izin yaz")
                store.put("access", arg)
            text = "Ajan erişimi • " + store.get("access", "yaz")
        elif key == "/persona":
            if arg:
                if arg not in ("aç", "kapa"):
                    raise ValueError("/persona aç veya /persona kapa")
                store.put("persona", arg)
            text = "Obliterated üslubu • " + ("açık" if store.flag("persona", True) else "kapalı")
        elif key == "/tasarruf":
            if arg:
                if arg not in ("aç", "kapa"):
                    raise ValueError("/tasarruf aç veya /tasarruf kapa")
                store.put("tasarruf", arg)
            text = ("Tasarruf • " + ("açık: Claude MCP sunucularını ve genel ayarlarını yüklemez"
                    if store.flag("tasarruf", True) else "kapalı: Claude tüm MCP ve ayarlarınla çalışır"))
        elif key == "/yönlendir":
            parts = arg.split()
            if parts and parts[0] == "yerel" and len(parts) == 2 and parts[1] in ("aç", "kapa"):
                store.put("router_local", parts[1])
            elif parts and parts[0] in ("aç", "kapa") and len(parts) == 1:
                if parts[0] == "aç" and not store.get("local"):
                    raise ValueError("Önce /model ile bir yerel model seç.")
                store.put("router", parts[0])
            elif parts:
                raise ValueError(COMMANDS["/yönlendir"])
            text = (f"Yerel yönlendirici • {'açık' if store.flag('router') else 'kapalı'}   "
                    f"filtresiz işleri yerele gönder • {'açık' if store.flag('router_local', True) else 'kapalı'}")
        elif key == "/kaydet":
            value = arg.split()[1:]
            if value:
                if value not in (["aç"], ["kapa"]):
                    raise ValueError("/kaydet otomatik aç veya /kaydet otomatik kapa")
                store.put("autocommit", value[0])
            text = ("Otomatik commit • " + ("açık: /uygula ve /otonom aktarımdan sonra commit'ler"
                    if store.flag("autocommit") else "kapalı: aktarımdan sonra /kaydet ile commit'le"))
        elif key == "/mcp":
            chosen = selected_mcp(store)
            parts = arg.split()
            if parts:
                name = mcp.find(parts[0])
                if not name:
                    raise ValueError(f"{parts[0]} adında bir MCP sunucusu Claude veya Codex ayarlarında yok. /mcp ile listele.")
                who = parts[1].lower() if len(parts) > 1 else "codex"
                targets = {"codex": ["Codex"], "claude": ["Claude"], "ikisi": ["Claude", "Codex"], "kapa": []}.get(who)
                if targets is None:
                    raise ValueError(COMMANDS["/mcp"])
                if targets:
                    chosen[name] = targets
                else:
                    chosen.pop(name, None)
                store.put("mcp", json.dumps(chosen))
            claude, codex = mcp.claude_servers(), mcp.codex_servers()
            lines = []
            for name in sorted({*claude, *codex}, key=str.lower):
                where = "/".join(a for a, servers in (("Claude", claude), ("Codex", codex)) if name in servers)
                active = chosen.get(name)
                lines.append(f"{'●' if active else '○'} {name:18} tanımlı: {where:13} açık: {', '.join(active) if active else '-'}")
            text = ("\n".join(lines) or "Claude veya Codex ayarlarında MCP sunucusu yok.") + (
                "\n\nAçık sunucular seçilen ajanın her çağrısına eklenir ve araç tanımları bağlamı büyütür "
                "(Roblox: Claude'a ~45k, Codex'e ~7k token). Ucuz olanı: /mcp Roblox_Studio codex. "
                "MCP araçları çalışma kopyasının dışında çalışır (ör. Studio'yu doğrudan değiştirir); /izin oku iken kapalıdır.")
        elif key == "/bütçe":
            if arg:
                if arg == "kapa":
                    store.put("budget", "")
                else:
                    try:
                        value = float(arg.replace(",", ".").lstrip("$"))
                    except ValueError:
                        value = -1
                    if not 0 < value <= 100:
                        raise ValueError("/bütçe 0.50 gibi bir dolar tutarı (0–100) ya da /bütçe kapa")
                    store.put("budget", f"{value:g}")
            limit = store.get("budget")
            text = (f"Bütçe • görev başına ${limit}  (Claude'un bildirdiği maliyet; aşılınca sonraki çağrı yapılmaz. "
                    "Codex maliyet bildirmez, sayılmaz.)" if limit else "Bütçe • sınırsız")
        elif key == "/testler":
            if arg:
                if arg not in ("aç", "kapa"):
                    raise ValueError("/testler aç veya /testler kapa")
                store.put("run_tests", arg)
            text = ("Yerel testler • " + ("açık: DUO planındaki test komutlarını Obliterated çalışma kopyasında "
                    "çalıştırır (yalnız pytest, npm test, cargo test gibi izinli komutlar, 5 dk sınır)"
                    if store.flag("run_tests") else "kapalı: testleri Codex kendi sandbox'ında çalıştırır"))
        elif key == "/tur":
            if arg:
                if not arg.isdecimal() or not 0 <= int(arg) <= 5:
                    raise ValueError("/tur 0 ile 5 arasında bir sayı alır.")
                store.put("rounds", arg)
            text = "DUO düzeltme turu • " + store.get("rounds", "2")
        elif key in ("/rol", "/ayar"):
            actor, _, value = arg.partition(" ")
            actor = actor.title()
            if key == "/ayar" and actor == "Codex" and value.split()[:1] == ["efor"]:
                level = value.split()[1] if len(value.split()) == 2 else ""
                if level not in ("low", "medium", "high", "xhigh", "varsayılan"):
                    raise ValueError("/ayar codex efor low|medium|high|xhigh|varsayılan")
                store.put("effort_Codex", "" if level == "varsayılan" else level)
                text = f"Codex akıl yürütme eforu • {level}"
            elif key == "/ayar" and actor == "Yerel":
                name, _, number = value.partition(" ")
                if name == "ctx" and number == "otomatik":
                    store.put("local_ctx", "")
                    text = "Yerel bağlam penceresi • otomatik (Ollama GPU belleğine göre seçer)"
                else:
                    if name != "ctx" or not number.isdecimal() or not 2048 <= int(number) <= 131072:
                        raise ValueError("/ayar yerel ctx 8192 veya /ayar yerel ctx otomatik  (2048–131072)")
                    store.put("local_ctx", number)
                    text = f"Yerel bağlam penceresi • {number}  (büyük değer daha çok GPU belleği ister)"
            else:
                if actor not in ("Claude", "Codex", "Yerel") or not value.strip():
                    raise ValueError(COMMANDS[key])
                name = ("role_" if key == "/rol" else "model_") + actor
                store.put(name, "" if value.strip() == "varsayılan" else value.strip())
                text = f"{actor} • {value.strip()}"
        elif key == "/pano":
            rows = store.board(30)
            text = "\n".join(f"{stamp[:5]}  {s} → {t}  [{topic}]  {body[:160]}" for s, t, topic, body, stamp, _ in rows)
            text = text or "Pano boş. Ajanlar arası mesajlar DUO ve paralel modda burada görünür."
        else:  # /panel
            fresh, tokens_out, cached = store.totals()
            lines = [f"Proje {self.project}", f"Oturum {store.session}   •   {len(self.pending)} sırada   •   "
                     f"erişim {store.get('access', 'yaz')}   •   düzeltme turu {store.get('rounds', '2')}"]
            for actor in ("Claude", "Codex"):
                lines.append(f"{actor:7} {store.get('model_' + actor) or 'varsayılan model'}   "
                             f"{store.get('role_' + actor) or 'varsayılan rol'}")
            lines.append(f"Yerel   {store.get('local') or 'seçilmedi'}   ctx {store.get('local_ctx') or 'otomatik'}")
            lines.append(f"Tasarruf {'açık' if store.flag('tasarruf', True) else 'kapalı'}   •   "
                         f"Persona {'açık' if store.flag('persona', True) else 'kapalı'}   •   "
                         f"yönlendirici {'açık' if store.flag('router') else 'kapalı'}")
            lines.append(f"Bu oturum • {fresh:,} yeni giriş (+{cached:,} önbellekten, çok ucuz) / {tokens_out:,} çıkış token")
            chosen = selected_mcp(store)
            lines.append("MCP • " + (", ".join(f"{n} ({'/'.join(a)})" for n, a in chosen.items()) or "kapalı"))
            lines.append(store.stats())
            lines.append(f"Bütçe {('$' + store.get('budget')) if store.get('budget') else 'sınırsız'}   •   "
                         f"yerel testler {'açık' if store.flag('run_tests') else 'kapalı'}   •   "
                         f"otomatik commit {'açık' if store.flag('autocommit') else 'kapalı'}")
            lines.append(f"Codex eforu • {store.get('effort_Codex') or 'varsayılan'}   •   Sağlayıcı kotası bilinmiyor.")
            text = "\n".join(lines)
        self.bus.say("Sistem", text, key)

    def demo(self) -> None:
        bus = self.bus
        bus.say("Sistem", "Örnek akış • Simülasyon. Model çağrısı ve dosya değişikliği yok.", "Demo")
        steps = [
            ("say", "Sen", "Arama kutusuna hızlı yazınca eski sonuçlar geliyor. Düzelt.", "Duo"),
            ("board", "Claude", "Codex", "plan", "T1 • Codex • Son sorguyu takip et, eski yanıtları at\n"
                                                  "T2 • Codex • Ters sırada dönen iki yanıt için test"),
            ("board", "Codex", "Claude", "rapor T1", "Yalnızca son sorgunun sonucu gösteriliyor. Test geçti."),
            ("board", "Claude", "Codex", "düzeltme isteği",
             "[medium] search.js Kutu temizlenince bekleyen istek listeyi tekrar doldurabilir."),
            ("board", "Codex", "Claude", "düzeltme raporu 1", "Temizlemede bekleyen sorgu iptal ediliyor. İki test geçti."),
            ("board", "Claude", "Codex", "onay", "Sorun kalmadı."),
            ("say", "Sistem", "Gerçek görevde /fark ile incele, /uygula ile projeye aktar.", "Demo sonu"),
        ]
        for step in steps:
            if step[0] == "say":
                bus.publish(Event("message", step[1], step[2], step[3], meta={"restored": True}))
            else:
                bus.publish(Event("board", step[1], step[4], step[3],
                                  meta={"sender": step[1], "to": step[2], "topic": step[3], "restored": True}))


QUESTION_WORDS = ("ne", "neden", "niye", "nasıl", "nerede", "hangi", "kim", "mi", "mı", "mu", "mü", "what", "why", "how")


def is_question(line: str) -> bool:
    """A question or a very short remark: answered by one agent, not built by a whole DUO run."""
    words = line.lower().rstrip(" ?!.").split()
    return line.rstrip().endswith("?") or len(words) <= 3 or (len(words) <= 6 and words[-1] in QUESTION_WORDS)


def root_for(path: Path) -> Path:
    result = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=path, capture_output=True, text=True,
                            encoding="utf-8", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        raise ValueError("Bir Git projesinin klasörünü seç.")
    return Path(result.stdout.strip()).resolve()


def ensure_demo() -> Path:
    demo = config.DEMO
    if not (demo / ".git").exists():
        demo.mkdir(parents=True, exist_ok=True)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.run(["git", "init", "-q"], cwd=demo, check=True, creationflags=flags)
        (demo / "README.md").write_text("# Obliterated demo\n", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=demo, check=True, creationflags=flags)
        subprocess.run(["git", "-c", "user.name=Obliterated", "-c", "user.email=demo@example.invalid", "commit",
                        "-qm", "Demo"], cwd=demo, check=True, creationflags=flags)
    return demo


def initial_project() -> Path:
    demo = ensure_demo()
    saved = config.DATA / "project.txt"
    try:
        return root_for(Path(saved.read_text(encoding="utf-8").strip())) if saved.exists() else demo
    except (OSError, ValueError):
        return demo
