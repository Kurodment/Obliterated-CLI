import concurrent.futures as futures
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path




from rich.console import Console
from rich.text import Text
from clodex.tasks import TaskManager, ACTIVE_STATUSES
from clodex.workflow import ClodexWorkflow

import runtime
import shutil
BASE = Path(os.environ["LOCALAPPDATA"])/"Programs/Clodex"
jobs=runtime.Jobs()
store=None
DEMO = BASE / "Obliterated-Demo"
BIN = BASE / "codex-cli/node_modules/@openai/codex-win32-x64/vendor/x86_64-pc-windows-msvc/bin"
CLAUDE = Path(shutil.which("claude.exe") or Path.home()/".local/bin/claude.exe")
CODEX = BIN/"codex.exe"
if not CODEX.exists():
    CODEX = Path(shutil.which("codex.exe") or "codex.exe")
os.environ["PATH"] = os.pathsep.join([str(BIN), str(CLAUDE.parent), os.environ["PATH"]])
for key in ("CODEX_APP_RUNTIME_CLI_PATH","CODEX_CLI_PATH","CODEX_WINDOWS_REGISTERED_CORE",
            "CODEX_WINDOWS_SANDBOX_PACKAGE_FAMILY","CODEX_APP_TOOLS_PIPE_PATH",
            "CODEX_TASK_WORKSPACE_VERIFYING_IDENTITY","CLAUDECODE","CLAUDE_PROJECT_DIR","CLODEX_REPO_ROOT"):
    os.environ.pop(key, None)
os.environ["PYTHONUTF8"] = "1"
ui = Console(highlight=False)
colors = {"Claude":"bright_yellow","Codex":"bright_cyan","Sen":"bright_white","Sistem":"bright_white","Uyarı":"bright_red"}
commands = {
    "/proje":"Git klasörü seç veya /proje C:\\yol yaz",
    "/ortak":"Claude planlar • Codex uygular • ikisi inceler",
    "/paralel":"Eş zamanlı analiz ve karşılıklı değerlendirme",
    "/codex":"Görevi doğrudan Codex'e gönder",
    "/claude":"Görevi doğrudan Claude Code'a gönder",
    "/durum":"Son ortak çalışmayı görüntüle veya izlemeye devam et",
    "/fark":"Son ortak çalışmadaki değişiklikleri gör",
    "/uygula":"Son onaylı görevin değişikliklerini projeye al",
    "/demo":"Örnek ajan diyaloğunu oynat",
    "/temizle":"Terminali ve kısa konuşma bağlamını temizle",
    "/yardım":"Komutları göster",
    "/çık":"Kapat",
}
def clean(value):
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "", str(value)).strip()

def say(actor, body, label=""):
    line = Text(f"[{actor}]", style=colors[actor])
    if label:
        line.append(" " + clean(label))
    ui.print(line)
    ui.print(Text(clean(body)))
    ui.print()

def banner(project):
    ui.clear()
    ui.print(Text("Obliterated CLI", style="bright_white"))
    ui.print(Text("Claude Code ve Codex  |  " + ("Deneme projesi" if project == DEMO else project.name)))
    ui.print()
    ui.print(Text("Proje seçmek için /proje, örnek akış için /demo, komutlar için /yardım yaz."))
    ui.print(Text("Tek görev için @claude veya @codex ile başla."))
    ui.print()

def example():
    say("Sistem","Örnek akış • Simülasyon. Model çağrısı ve dosya değişikliği yok.")
    for actor, label, body in [
        ("Sen","Ortak","Arama kutusuna hızlı yazınca eski sonuçlar geliyor. Düzelt."),
        ("Claude","Codex'e plan","Eski istek yeni yanıttan sonra tamamlanabiliyor. Son sorguyu takip et ve ters sırada dönen iki yanıtı test et."),
        ("Codex","Claude'a rapor","Yalnızca son sorgunun sonucunu gösteriyorum. İki yanıtın sırasını değiştiren test geçti."),
        ("Claude","Düzeltme isteği","Kullanıcı kutuyu temizlediğinde bekleyen istek listeyi tekrar doldurabilir. Bu durumu da kapsa."),
        ("Codex","Yeni inceleme","Temizleme sırasında bekleyen sorguyu geçersiz kıldım. İki test de geçti."),
        ("Sistem","Örnek sonu","Gerçek bir ortak görevde değişiklikleri /fark ile görür, /uygula ile projeye alırsın.")]:
        say(actor,body,label)

def root_for(path):
    result = subprocess.run(["git","rev-parse","--show-toplevel"],cwd=path,
                            capture_output=True,text=True,encoding="utf-8")
    if result.returncode:
        raise ValueError("Bir Git projesinin klasörünü seç.")
    return Path(result.stdout.strip()).resolve()

def agent(actor, task, readonly=False):
    role=store.get("role_"+actor)
    model=store.get("model_"+actor)
    if role:
        task="Uzmanlık alanın: "+role+"\n"+task
    readonly=readonly or store.get("access")=="oku"
    if actor=="Claude":
        args=[CLAUDE,"-p","--output-format","json","--permission-mode","plan" if readonly else "acceptEdits"]
        if readonly:
            args.extend(["--tools","Read,Grep,Glob,WebSearch,WebFetch"])
        if model:
            args.extend(["--model",model])
    else:
        args=[CODEX,"exec","--json","--sandbox","read-only" if readonly else "workspace-write"]
        if model:
            args.extend(["-m",model])
        args.append("-")
    result=jobs.invoke(actor,args,task)
    body=result.stdout.strip()
    if actor=="Claude" and body:
        parsed=json.loads(body)
        body=parsed.get("result") or parsed.get("api_error") or ""
        if parsed.get("is_error"):
            raise RuntimeError(body)
        if parsed.get("usage"):
            store.meter(actor,parsed["usage"])
    elif actor=="Codex":
        answer=[]
        errors=[]
        for row in body.splitlines():
            try:
                event=json.loads(row)
            except ValueError:
                continue
            item=event.get("item",{})
            if event.get("type")=="item.completed" and item.get("type")=="agent_message":
                answer.append(item.get("text",""))
            if event.get("type")=="turn.completed" and event.get("usage"):
                store.meter(actor,event["usage"])
            if event.get("type") in ("error","turn.failed"):
                errors.append(event.get("message") or str(event.get("error","")))
        body="\n".join(answer)
        if not body and errors:
            raise RuntimeError(errors[-1])
    if result.returncode or not body:
        raise RuntimeError(body or result.stderr[-600:] or "Yanıt alınamadı.")
    return body

def parallel(task):
    roles = {"Claude":"Gereksinimleri, kullanıcı deneyimini ve sınır durumlarını incele.",
             "Codex":"Kodun uygulamasını, olası hataları ve test kapsamını incele."}
    reports = {}
    with futures.ThreadPoolExecutor(max_workers=2) as pool:
        for turn in range(2):
            pending = {}
            for actor, role in roles.items():
                other = "Codex" if actor == "Claude" else "Claude"
                instruction = role if not turn else (
                    f"Kendi ilk değerlendirmen: {reports[actor]}\n{other} raporu: {reports[other]}\n"
                    "Diğer raporu kanıtlarla değerlendir. Uzlaştığınız ve ayrıldığınız noktaları belirt.")
                prompt = f"Yalnızca incele, dosya değiştirme. Türkçe ve kısa yanıt ver.\n{task}\n{instruction}"
                pending[pool.submit(agent,actor,prompt,True)] = actor
            say("Sistem","Claude ve Codex aynı anda inceliyor." if not turn else "İki ilk rapor karşılıklı iletildi.")
            for job in futures.as_completed(pending):
                actor = pending[job]
                try:
                    reports[actor] = job.result()
                    say(actor,reports[actor],"Karşı değerlendirme" if turn else "İlk inceleme")
                except Exception as error:
                    say("Uyarı",error,actor)
            if len(reports) < 2:
                say("Sistem","İki yanıt da gerekli olduğu için karşı değerlendirme yapılamadı.")
                break
    return reports

def show_artifacts(folder, seen, manager):
    files = [folder/"01-claude-plan.json", folder/"02-codex-implementation.md"]
    files += sorted([*folder.glob("audit-attempt-*.json"), *folder.glob("fix-attempt-*.md")],
                    key=lambda p:p.stat().st_mtime_ns)
    for path in files:
        if path in seen or not path.exists():
            continue
        raw = path.read_text(encoding="utf-8",errors="replace").strip()
        if not raw:
            continue
        try:
            if path.suffix == ".md":
                report = raw.split("stderr:\n",1)[0].strip()
                say("Codex", report or "Rapor metni alınamadı.", "Düzeltme" if path.name.startswith("fix") else "Uygulama ve test")
            elif path.name.startswith("01"):
                plan = json.loads(raw)
                steps = [plan["goal"], *["• "+s for s in plan["implementation_spec"]]]
                steps += ["Test  "+s for s in plan.get("test_commands",[])]
                say("Claude","\n".join(steps),"Codex'e plan")
            else:
                verdict = json.loads(raw)
                reviewer = verdict.get("reviewer_id")
                backend = next((item["backend"] for item in manager.config.reviewers if item["id"] == reviewer),None)
                actor = {"claude":"Claude","codex":"Codex"}.get(backend,"Sistem")
                detail = [verdict.get("summary",""), *[str(item) for item in verdict.get("required_fixes",[])]]
                say(actor,"\n".join(detail),"İnceleme • "+str(reviewer))
            seen.add(path)
        except json.JSONDecodeError:
            continue

def watch(manager, ident):
    seen = set()
    changed = None
    try:
        while True:
            jobs.run_id=ident
            if jobs.stop.is_set():
                manager.cancel(ident)
                say("Sistem","Durdurma isteği işlendi.")
                return
            run = manager.get(ident)["run"]
            folder = Path(run["artifacts_dir"])
            show_artifacts(folder, seen, manager)
            status = run["status"]
            if status not in ACTIVE_STATUSES:
                if status == "approved":
                    say("Sistem","Ortak inceleme onaylandı. /fark ile incele, /uygula ile projeye al.")
                elif status == "applied":
                    say("Sistem","Değişiklikler projeye alındı.")
                else:
                    say("Uyarı",run.get("error") or status,"Ortak görev")
                return
            stage = "Claude planlıyor"
            if (folder/"01-claude-plan.json").exists():
                stage = "Codex uyguluyor"
            if (folder/"02-codex-implementation.md").exists():
                stage = "İnceleme ve düzeltme"
            if stage != changed:
                say("Sistem",stage,"Ortak görev")
                changed = stage
            time.sleep(1)
    except KeyboardInterrupt:
        say("Sistem","İzleme durdu. Görev arka planda sürebilir. /durum ile devam et.")

