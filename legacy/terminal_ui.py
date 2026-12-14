import os, sys, time, threading
from pathlib import Path
from rich.text import Text
from textual.app import App, ComposeResult
from textual.containers import Vertical, Horizontal, VerticalScroll
from textual.widgets import Static, Input, Label
from textual.binding import Binding
import obliterated as core
import local_chat
import runtime
from collections import deque
core.commands.update({
    "/yeni":"Yeni oturum aç", "/geçmiş":"Kayıtları listele", "/devam":"Oturuma dön • /devam 3",
    "/not":"Proje notunu gör veya değiştir • /not sil", "/rol":"Örnek /rol codex test mühendisi",
    "/ayar":"Örnek /ayar claude opus • sıfırlamak için varsayılan",
    "/izin":"Tekli modda oku veya yaz • /izin oku",
    "/panel":"Rolleri, izinleri, kuyruğu ve ölçülen tokenları gör",
    "/durdur":"Aktif işi durdur • paralelde /durdur claude",
    "/kuyruk":"Sıradaki mesajları gör • /kuyruk sil", "/otonom":"Ortak çalışma sonrası onaylı yamayı uygula",
    "/araçlar":"MCP ve eklenti yapılandırması", "/oku":"Projedeki metin dosyasını göster",
    "/git":"Git durumunu göster", "/terminal":"PowerShell komutu çalıştır",
    "/web":"Codex ile internet araştırması", "/studio":"LM Studio modellerini listele veya /studio 1",
    "/sürüm":"Kurulum ve güncelleme bilgisi",
})

core.commands.update({"/yerel":"Ollama ile yerel sohbet", "/model":"Yerel modelleri listele veya /model 1 ile seç"})

MINT = "#68e6ca"
PEACH = "#ffa77e"
VIOLET = "#ff8b98"
MUTED = "#98a6c0"
COLORS = {"Yerel":"#ff747e", "Sen":VIOLET, "Claude":PEACH, "Codex":MINT, "Sistem":MUTED, "Uyarı":"#ff7786"}
MODES = {"ortak":"Ortak", "paralel":"Paralel", "codex":"Codex", "claude":"Claude", "yerel":"Yerel"}
GLYPHS = {
"O":"01110 11011 11011 11011 01110", "B":"11110 11001 11110 11001 11110",
"L":"11000 11000 11000 11000 11111", "I":"1111 0110 0110 0110 1111",
"T":"111111 001100 001100 001100 001100", "E":"11111 11000 11110 11000 11111",
"R":"11110 11001 11110 11011 11001", "A":"01110 11011 11111 11011 11011",
"D":"11110 11011 11011 11011 11110"}
def logo():
    text = Text(no_wrap=True)
    for row, color in enumerate(["#fff4ef","#ffb7b0","#ff797a","#e43a51","#a71e39"]):
        pixels = "0".join(GLYPHS[c].split()[row] for c in "OBLITERATED")
        text.append(pixels.replace("0"," ").replace("1","█"),color)
        if row < 4:
            text.append("\n")
    return text

class Choice(Static):
    def __init__(self, cmd, name):
        self.command = cmd
        super().__init__(name, classes="choice",id="mode_"+cmd)
    def on_click(self):
        self.app.select_mode(self.command)

class Action(Static):
    def __init__(self, cmd, name):
        self.command=cmd
        super().__init__(name,classes="action")
    def on_click(self):
        self.app.submit(self.command)

class Obliterated(App):
    TITLE = "Obliterated CLI"
    ENABLE_COMMAND_PALETTE = False
    BINDINGS = [
        Binding("tab","cycle",priority=True), Binding("f1","help",priority=True),
        Binding("f2","project",priority=True), Binding("f3","demo",priority=True),
        Binding("ctrl+l","reset_view",priority=True), Binding("ctrl+q","leave",priority=True),
        Binding("pageup","scroll_up",priority=True),Binding("pagedown","scroll_down",priority=True)]
    CSS = """
    Screen { background: #100e12; color: #e5e8f4; }
    #top { height: 3; background: #20151b; padding: 1 3; }
    #brand { width: 1fr; color: #ff8992; text-style: bold; }
    #project { width: auto; max-width: 55%; color: #bac4d7; height: 1; }
    #home { height: 1fr; align: center middle; }
    #logo { width: auto; height: 5; margin-bottom: 1; }
    #small { display:none; color:#ff8992; text-style:bold; width:auto; }
    #pair { width:auto; height:1; margin-bottom: 1; }
    #actions { height: 3; width:auto; align:center middle; }
    .action { width:auto; padding: 0 2; color:#becae0; }
    .action:hover { color: #ffffff; background:#482028; }
    #feed { height:1fr; display:none; padding: 1 3; scrollbar-size: 1 1; }
    .message { height:auto; padding: 0 2; margin-bottom:1; border-left: thick #55617d; }
    #dock { height:auto; padding: 0 3; }
    #modes { height:1; margin-bottom: 1; }
    .choice { width:auto; padding:0 2; height:1; color:#a3aec6; }
    .choice:hover { background:#23293b; }
    .selected { color:#110d1c; background:#ff7780; text-style:bold; }
    #status { width:1fr; text-align:right; color:#68e6ca; height:1; }
    #entry { height:3; border:round #bc4654; background:#1e151c; padding:0 1; }
    #entry:focus { border:round #f26675; }
    #entry>.input--placeholder {color:#a1acc4;}
    #hint { height:1; margin: 0 0 1 1; color:#98a6c0; }
    Screen.narrow #logo {display:none;}
    Screen.narrow #small {display:block;}
    Screen.narrow .choice, Screen.narrow .action {padding:0 1;}
    Screen.narrow #dock, Screen.narrow #feed {padding:0 1;}
    Screen.short #top {height:1; padding:0 1;}
    Screen.short #actions {height:1;}
    Screen.short #hint {margin:0;}
    Screen.short #logo {display:none;}
    Screen.short #small {display:block;}
    """
    def __init__(self,project):
        super().__init__()
        self.project = project
        self.local_history = []
        models=local_chat.installed()
        self.local_model=models[0] if len(models)==1 else None
        self.mode = "ortak"
        self.context = []
        self.busy = False
        self.thread_id = threading.get_ident()
        self.start_time = 0
        self.phase = ""
        self.sent = []
        self.cursor_index = 0
        self.original_say = core.say
        self.pending=deque(maxlen=40)
        self.channel=None
        self.restore_mode=False
        self.discard=False

    def compose(self) -> ComposeResult:
        with Horizontal(id="top"):
            yield Label("▰╱  OBLITERATED  CLI",id="brand")
            yield Static(id="project",markup=False)
        with Vertical(id="home"):
            yield Static(logo(),id="logo")
            yield Static("O B L I T E R A T E D",id="small")
            yield Static("[#ffa77e]● Claude[/]    [#68e6ca]● Codex[/]    [#ff747e]● Ollama[/]  /model",id="pair")
            with Horizontal(id="actions"):
                yield Action("/proje","[bold #ff8992]F2[/]  Proje seç")
                yield Action("/demo","[bold #ff8992]F3[/]  Örnek akış")
                yield Action("/yardım","[bold #ff8992]F1[/]  Komutlar")
        yield VerticalScroll(id="feed")
        with Vertical(id="dock"):
            with Horizontal(id="modes"):
                for cmd,name in MODES.items():
                    yield Choice(cmd,name)
                yield Static(id="status",markup=False)
            yield Input(id="entry",placeholder="Görevi yaz veya / ile komutları aç…")
            yield Static(id="hint",markup=False)

    def on_mount(self):
        core.say = self.report
        self.field = self.query_one(Input)
        self.set_project()
        self.select_mode("ortak")
        self.restore()
        self.set_interval(.25,self.tick)
        self.tick()

    def on_unmount(self):
        core.say = self.original_say

    def on_resize(self, event):
        self.screen.set_class(event.size.width<76,"narrow")
        self.screen.set_class(event.size.height<22,"short")

    def set_project(self):
        os.chdir(self.project)
        self.db=runtime.Store(self.project)
        core.store=self.db
        models=local_chat.installed()
        self.local_model=self.db.get("local",models[0] if len(models)==1 else None)
        (runtime.DATA/"project.txt").write_text(str(self.project),encoding="utf-8")
        name = "Deneme projesi" if self.project==core.DEMO else self.project.name
        self.query_one("#project",Static).update("◆  "+name)
        self.local_history.clear()
        self.context.clear()
        self.sent.clear()
        self.cursor_index=0

    def restore(self):
        self.context.clear()
        self.local_history.clear()
        self.sent.clear()
        self.restore_mode=True
        try:
            for actor,body,label,channel,stamp in self.db.recent():
                self.report(actor,body,label,stamp)
                if actor=="Sen":
                    self.sent.append(body)
                if channel=="yerel":
                    if actor in ("Sen","Yerel"):
                        self.local_history.append({"role":"user" if actor=="Sen" else "assistant","content":body})
                elif actor in ("Sen","Claude","Codex"):
                    self.context.append(actor+": "+body[:1800])
            self.cursor_index=len(self.sent)
        finally:
            self.restore_mode=False

    def select_mode(self, mode):
        if self.busy:
            return
        self.mode=mode
        for widget in self.query(Choice):
            widget.set_class(widget.command==mode,"selected")
        self.field.placeholder = {"yerel":"Yerel sohbet   "+(self.local_model or "/model ile model seç"),"ortak":"Bir görev yaz…  Claude planlasın, Codex uygulasın.",
            "paralel":"İki ajanın birlikte incelemesini istediğin konuyu yaz…",
            "claude":"Claude Code’a mesaj gönder…","codex":"Codex’e mesaj gönder…"}[mode]
        self.field.focus()
        self.update_hint()

    def update_hint(self):
        val=self.field.value
        if val.startswith("/") and " " not in val:
            hint="   ".join(key for key in core.commands if key.startswith(val)) or "F1  Komutlar"
        else:
            hint="Enter  Gönder    Tab  Mod değiştir    /  Komutlar    ↑  Geçmiş    Ctrl+Q  Çık"
        if self.busy:
            hint=f"/durdur  Durdur    /kuyruk  Sıradaki {len(self.pending)} görev    @codex veya @claude  Mesaj ekle"
        self.query_one("#hint",Static).update(hint)

    def on_input_changed(self):
        self.update_hint()

    def tick(self):
        elapsed=int(time.monotonic()-self.start_time)
        state="●  Hazır"
        if self.busy:
            spinner="◐◓◑◒"[int(time.monotonic()*4)%4]
            state=f"{spinner}  {self.phase}  {elapsed//60:02}:{elapsed%60:02}"
        self.query_one("#status",Static).update(state)

    def report(self,actor,body,label="",stamp=None):
        if threading.get_ident()!=self.thread_id:
            return self.call_from_thread(self.report,actor,body,label)
        if self.busy and self.discard and actor=="Yerel":
            return
        if self.channel and not self.restore_mode and actor in ("Sen","Claude","Codex","Yerel","Uyarı"):
            self.db.log(actor,core.clean(body),label,self.channel)
        self.query_one("#home").display=False
        feed=self.query_one("#feed",VerticalScroll)
        feed.display=True
        color=COLORS.get(actor,MUTED)
        title=Text("●  "+actor,style="bold "+color)
        if label:
            title.append("   "+core.clean(label),MUTED)
        title.append("    "+(stamp[:5] if stamp else time.strftime("%H:%M")),"#8893ae")
        title.append("\n"+core.clean(body),"#e4e9f6")
        item=Static(title,classes="message")
        item.styles.border_left=("thick",color)
        feed.mount(item)
        feed.call_after_refresh(feed.scroll_end,animate=False)
        if actor=="Sistem" and len(str(body))<40 and self.busy:
            self.phase=str(body)

    def action_cycle(self):
        modes=list(MODES)
        self.select_mode(modes[(modes.index(self.mode)+1)%len(modes)])
    def action_help(self): self.submit("/yardım")
    def action_project(self): self.submit("/proje")
    def action_demo(self): self.submit("/demo")
    def action_reset_view(self): self.submit("/temizle")
    def action_leave(self):
        if self.busy:
            self.notify("Görev çalışıyor. Çıkmadan önce tamamlanmasını bekle.")
        else:
            self.exit()
    def action_scroll_up(self): self.query_one("#feed").scroll_page_up()
    def action_scroll_down(self): self.query_one("#feed").scroll_page_down()

    def on_key(self,event):
        if event.key in ("up","down") and self.sent and not self.busy:
            self.cursor_index=max(0,min(len(self.sent),self.cursor_index+(-1 if event.key=="up" else 1)))
            self.field.value=self.sent[self.cursor_index] if self.cursor_index<len(self.sent) else ""
            self.field.cursor_position=len(self.field.value)
        if event.key=="escape":
            self.field.value=""
            self.field.focus()

    def on_input_submitted(self,event):
        if event.value.strip():
            self.sent.append(event.value)
            self.cursor_index=len(self.sent)
            self.field.value=""
            self.submit(event.value.strip())

    def submit(self,line):
        try:
            self.route(line)
        except Exception as exc:
            self.report("Uyarı",str(exc))

    def route(self,line):
        first,_,rest=line.partition(" ")
        key=first.lower()
        arg=rest.strip()
        if key=="/kuyruk":
            if arg=="sil":
                self.pending.clear()
            self.report("Sistem","\n".join(self.pending) or "Kuyruk boş.","Kuyruk")
            return
        if self.busy:
            if key=="/durdur":
                if arg and (self.channel!="paralel" or arg.lower() not in ("claude","codex")):
                    raise ValueError("Tek ajan seçimi yalnızca paralel modda kullanılabilir.")
                self.discard=not bool(arg)
                job=core.jobs
                self.run_worker(lambda: job.cancel(arg.title() or None),thread=True)
                self.report("Sistem","Durdurma istendi. Yerel modelin devam eden yanıtı varsa kullanılmayacak.")
            elif key.startswith("/") and key[1:] not in MODES:
                self.notify("Görev sürüyor. /durdur veya /kuyruk kullan.")
            else:
                if len(self.pending)==self.pending.maxlen:
                    self.notify("Kuyruk dolu.")
                    return
                target = self.channel if self.channel in MODES else self.mode
                self.pending.append(line if first.startswith(("@","/")) else "/"+target+" "+line)
                self.notify(f"Sıraya alındı • {len(self.pending)}")
            return
        if key=="/durdur":
            self.notify("Çalışan görev yok.")
            return
        if key in ("/geçmiş","/panel","/araçlar","/not","/rol","/ayar","/izin","/sürüm"):
            self.settings(key,arg)
            return
        if key in ("/devam","/yeni","/temizle"):
            if key=="/devam":
                self.db.select(arg)
            else:
                self.db.new()
            self.query_one("#feed").remove_children()
            self.query_one("#feed").display=False
            self.query_one("#home").display=True
            self.restore()
            return
        if key in ("/çık","/quit","/exit"):
            self.exit()
            return
        if key in ("/yardım","/help","/?","/"):
            self.report("Sistem","\n".join(f"{k:12} {v}" for k,v in core.commands.items()),"Komutlar")
            return
        if key=="/demo":
            core.example()
            return
        if key in ("/temizle","/proje"):
            if key=="/proje":
                path=rest.strip().strip('"')
                if not path:
                    import tkinter as tk
                    from tkinter.filedialog import askdirectory
                    picker=tk.Tk()
                    picker.withdraw()
                    picker.attributes("-topmost",True)
                    try:
                        path=askdirectory(parent=picker,title="Obliterated CLI • Git projesini seç",initialdir=Path.home())
                    finally:
                        picker.destroy()
                    if not path:
                        return
                try:
                    self.project=core.root_for(Path(path).expanduser())
                except (OSError,ValueError) as exc:
                    self.report("Uyarı",exc)
                    return
            self.set_project()
            self.query_one("#feed").remove_children()
            self.query_one("#feed").display=False
            self.query_one("#home").display=True
            self.restore()
            self.field.focus()
            return
        mode=self.mode
        if first.startswith(("/","@")) and key[1:] in MODES:
            mode=key[1:]
            if not rest.strip():
                self.select_mode(mode)
                return
            line=rest.strip()
        elif key in ("/model","/studio","/oku","/git","/terminal","/web","/otonom"):
            mode=key
            line=rest.strip()
        elif key in ("/durum","/fark","/uygula"):
            mode=key
        elif key.startswith("/"):
            self.report("Uyarı","Komut bulunamadı. F1 ile komutları aç.")
            return
        if mode=="/otonom" and not line:
            raise ValueError("/otonom komutundan sonra görevi yaz.")
        self.channel=mode if mode in MODES or mode in ("/otonom","/web") else None
        self.discard=False
        core.jobs=runtime.Jobs()
        self.busy=True
        self.phase=MODES.get(mode,mode.lstrip("/").title())
        self.update_hint()
        self.start_time=time.monotonic()
        self.tick()
        self.report("Sen",line or mode,self.phase)
        self.run_worker(lambda:self.execute(mode,line),thread=True,exit_on_error=False)

    def activate_local(self):
        self.mode="yerel"

    def finish(self):
        self.busy=False
        self.channel=None
        self.select_mode(self.mode)
        self.tick()
        self.field.focus()

        if self.pending and self.discard:
            self.pending.clear()
        if self.pending:
            self.call_later(self.submit,self.pending.popleft())

    def settings(self,key,arg):
        if key=="/geçmiş":
            text=self.db.sessions()
        elif key=="/sürüm":
            text="Obliterated CLI "+runtime.VERSION+"   •   Güncelleme için yeni kurulum paketini çalıştır."
        elif key=="/araçlar":
            text=runtime.tools_info()
        elif key=="/not":
            if arg:
                self.db.put("note","" if arg=="sil" else arg)
            text=self.db.get("note") or "Proje notu boş. Notlar bulut görevlerine eklenir."
        elif key=="/izin":
            if arg:
                if arg not in ("oku","yaz"):
                    raise ValueError("/izin oku veya /izin yaz")
                self.db.put("access",arg)
            text="Tek ajan erişimi • "+self.db.get("access","yaz")
        elif key in ("/rol","/ayar"):
            actor,_,value=arg.partition(" ")
            if actor.title() not in ("Claude","Codex") or not value.strip():
                raise ValueError(core.commands[key])
            name=("role_" if key=="/rol" else "model_")+actor.title()
            self.db.put(name,"" if value=="varsayılan" else value)
            text=f"{actor.title()} • {value} (tekli ve paralel)"
        else:
            lines=[f"Oturum {self.db.session}   •   {len(self.pending)} sırada   •   Tekli erişim {self.db.get('access','yaz')}"]
            for actor in ("Claude","Codex"):
                lines.append(actor+"   "+(self.db.get("model_"+actor) or "varsayılan model")+"   "+(self.db.get("role_"+actor) or "varsayılan rol"))
            lines.extend([self.local_model or "Yerel model seçilmedi", self.db.stats(),
                "Ortak Clodex çağrıları toplama dahil değil. Kalan sağlayıcı kotası bilinmiyor."])
            text="\n".join(lines)
        self.report("Sistem",text,key)

    def execute(self,mode,line):
        try:
            if mode in ("/terminal","/git","/oku","/web"):
                self.tool(mode,line)
                return
            if mode in ("/model","/studio"):
                try:
                    names=local_chat.studio_models() if mode=="/studio" else local_chat.available()
                except RuntimeError as exc:
                    if mode=="/studio": raise
                    names=local_chat.installed()
                    self.report("Uyarı",str(exc),"Ollama")
                    if names:
                        self.report("Sistem","\n".join(names),"Diskteki model kayıtları")
                    return
                if not names:
                    self.report("Sistem","Ollama yerel model bildirmedi.")
                    return
                if not line:
                    self.report("Sistem","\n".join(f"{n}  {name}" for n,name in enumerate(names,1))+f"\n{mode} 1 ile seç.","Yerel modeller")
                    return
                if line.isdecimal() and 1<=int(line)<=len(names):
                    line=names[int(line)-1]
                if line not in names:
                    raise ValueError("Geçersiz seçim. /model ile listeyi aç.")
                self.local_model=line
                self.db.put("local",line)
                self.local_history.clear()
                self.report("Yerel",line,"Model seçildi")
                self.call_from_thread(self.activate_local)
                return
            if mode=="yerel":
                if not self.local_model:
                    raise ValueError("/model ile yerel model seç.")
                history=list(self.local_history)
                answer=local_chat.chat(self.local_model,history,line,self.db.meter)
                if self.discard: return
                self.local_history=history
                self.report("Yerel",answer,self.local_model)
                return
            manager=core.TaskManager(self.project)
            if mode.startswith("/") and mode!="/otonom":
                self.inspect_run(manager,mode)
                return
            task=("Önceki konuşmadan kısa bağlam:\n"+"\n".join(self.context[-6:])+"\n\n" if self.context else "")+"Kullanıcı isteği: "+line
            self.context.append("Sen: "+line[:1800])
            if self.db.get("note"):
                task="Proje notu: "+self.db.get("note")+"\n"+task
            if mode in ("ortak","/otonom"):
                if self.db.get("access")=="oku":
                    raise ValueError("Salt okunur modda /paralel kullan. Geliştirme için /izin yaz.")
                run=manager.start(task,workspace_backend="git-worktree")
                core.watch(manager,run.run_id)
                state=manager.get(run.run_id)["run"]["status"]
                self.context.append("Ortak görev: "+state)
                if mode=="/otonom" and state=="approved" and not core.jobs.stop.is_set():
                    result=core.ClodexWorkflow(self.project).apply_run(run.run_id)
                    self.report("Sistem","Onaylı yama uygulandı." if result.status=="applied" else str(result.data))
            elif mode=="paralel":
                for actor,body in core.parallel(task).items():
                    self.context.append(actor+": "+body[:1800])
            else:
                actor=MODES[mode]
                body=core.agent(actor,task)
                self.report(actor,body)
                self.context.append(actor+": "+body[:1800])
        except Exception as exc:
            self.report("Uyarı",str(exc) or type(exc).__name__)
        finally:
            self.call_from_thread(self.finish)

    def tool(self,mode,line):
        if mode=="/oku":
            path=(self.project/line.strip('"')).resolve()
            if not path.is_relative_to(self.project) or not path.is_file():
                raise ValueError("Proje içinde bir metin dosyası seç.")
            with path.open(encoding="utf-8-sig") as handle:
                body=handle.read(24000)
        elif mode=="/web":
            if not line: raise ValueError("Araştırma konusunu yaz.")
            self.report("Codex",core.agent("Codex","Web araması yap ve kaynak bağlantılarını ver: "+line,True),"Araştırma")
            return
        else:
            if mode=="/terminal":
                if not line or self.db.get("access")=="oku":
                    raise ValueError("PowerShell komutu ve yazma izni gerekiyor.")
                args=["powershell.exe","-NoProfile","-NonInteractive","-Command","[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); "+line]
            else:
                args=["git","status","--short","--branch"]
            result=core.jobs.invoke("Terminal",args,"")
            body=(result.stdout+result.stderr)[:24000] or f"Çıkış kodu {result.returncode}"
        self.report("Sistem",body,mode)

    def inspect_run(self,manager,mode):
        runs=[r for r in manager.state.list_runs() if r.get("artifacts_dir") and not r["id"].startswith("native-")]
        if not runs:
            self.report("Sistem","Bu projede henüz ortak görev yok.")
            return
        run=runs[0]
        self.report("Sistem",run.get("task") or run["id"],"Son ortak görev")
        if mode=="/durum":
            core.watch(manager,run["id"])
        elif mode=="/fark":
            path=Path(run["artifacts_dir"])/"changes.diff"
            self.report("Sistem",(path.read_text(encoding="utf-8",errors="replace") or "Fark boş.") if path.exists() else "Henüz fark yok.")
        elif self.db.get("access")=="oku":
            raise ValueError("Salt okunur modda yama uygulanamaz.")
        elif run["status"]!="approved":
            self.report("Uyarı","Son görev uygulama için onaylı değil.")
        else:
            result=core.ClodexWorkflow(self.project).apply_run(run["id"])
            self.report("Sistem","Değişiklikler uygulandı." if result.status=="applied" else str(result.data))

def launch():
    if not (core.DEMO/".git").exists():
        import subprocess
        core.DEMO.mkdir(parents=True,exist_ok=True)
        subprocess.run(["git","init","-q"],cwd=core.DEMO,check=True)
        subprocess.run(["git","-c","user.name=Obliterated","-c","user.email=demo@example.invalid","commit","--allow-empty","-qm","Demo"],cwd=core.DEMO,check=True)
    saved=runtime.DATA/"project.txt"
    selected=Path(saved.read_text(encoding="utf-8")) if saved.exists() else core.DEMO
    try:
        project=core.root_for(selected)
    except (OSError, ValueError):
        project=core.DEMO
    Obliterated(project).run()

if __name__=="__main__":
    launch()
