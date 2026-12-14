import json
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

INSTALL = Path(__file__).resolve().parent
PYTHON = INSTALL / "Scripts/python.exe"
BRIDGE = INSTALL / "run_clodex.py"
CLAUDE = Path.home() / ".local/bin/claude.exe"
CODEX = INSTALL / "codex-cli/node_modules/@openai/codex-win32-x64/vendor/x86_64-pc-windows-msvc/bin/codex.exe"
DEMO = Path(sys.argv[1])
ACTIVE = {"queued", "running", "cancel_requested"}
STAGES = {
    "claude-plan": "Claude planı hazırlıyor",
    "claude-audit": "Claude değişiklikleri inceliyor",
    "codex-audit": "Codex değişiklikleri inceliyor",
}
ENV = os.environ.copy()
for name in ("CODEX_APP_RUNTIME_CLI_PATH", "CODEX_CLI_PATH", "CODEX_WINDOWS_REGISTERED_CORE",
             "CODEX_WINDOWS_SANDBOX_PACKAGE_FAMILY", "CODEX_APP_TOOLS_PIPE_PATH",
             "CODEX_TASK_WORKSPACE_VERIFYING_IDENTITY", "CLAUDECODE"):
    ENV.pop(name, None)

def command(argv, cwd, prompt=None):
    return subprocess.run(
        [str(arg) for arg in argv], cwd=cwd, input=prompt if prompt is not None else "",
        text=True, encoding="utf-8", errors="replace", env=ENV,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW,
    )

def clodex(cwd, *args):
    result = command([PYTHON, BRIDGE, "--json", *args], cwd)
    try:
        return json.loads(result.stdout)
    except ValueError:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip() or "Clodex yanıt vermedi.") from None

class Panel:
    def __init__(self, root):
        self.root = root
        self.project = DEMO
        self.approved = None
        self.events = queue.Queue()
        self.mode = tk.StringVar(value="İkisi birlikte")
        self.project_label = tk.StringVar()
        self.state = tk.StringVar(value="Hazır")
        root.title("Clodex | Claude Code ve Codex")
        root.geometry("880x670")
        root.minsize(620, 480)
        root.option_add("*Font", "{Segoe UI} 11")
        frame = ttk.Frame(root, padding=20)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="Claude Code ve Codex", font=("Segoe UI", 20, "bold")).pack(anchor="w")
        header = ttk.Frame(frame)
        header.pack(fill="x", pady=(14, 12))
        self.choose_button = ttk.Button(header, text="Proje seç…", command=self.choose)
        self.choose_button.pack(side="right")
        ttk.Label(header, textvariable=self.project_label).pack(side="left")
        self.show_project()
        ttk.Label(frame, text="Görevi kime göndermek istiyorsun?").pack(anchor="w")
        modes = ttk.Frame(frame)
        modes.pack(anchor="w", pady=(2, 10))
        for option in ("İkisi birlikte", "Codex", "Claude Code"):
            ttk.Radiobutton(modes, text=option, value=option, variable=self.mode).pack(side="left", padx=(0, 18))
        self.prompt = tk.Text(frame, height=5, wrap="word", padx=9, pady=7)
        self.prompt.pack(fill="x")
        self.prompt.bind("<Control-Return>", lambda _: self.send())
        controls = ttk.Frame(frame)
        controls.pack(fill="x", pady=(10, 14))
        self.send_button = ttk.Button(controls, text="Gönder", command=self.send)
        self.send_button.pack(side="left")
        self.apply_button = ttk.Button(controls, text="Onaylanan değişikliği uygula", command=self.apply, state="disabled")
        self.apply_button.pack(side="left", padx=8)
        ttk.Label(controls, textvariable=self.state).pack(side="right")
        ttk.Label(frame, text="Görev akışı ve yanıtlar").pack(anchor="w")
        self.log = ScrolledText(frame, height=12, state="disabled", wrap="word", padx=9, pady=7)
        self.log.pack(fill="both", expand=True, pady=(5, 0))
        self.write("İkisi birlikte seçildiğinde Claude planlar, Codex uygular ve ikisi sonucu inceler. Ortak görev ayrı bir Git çalışma kopyasında çalışır.")
        self.prompt.focus_set()
        root.after(100, self.pump)

    def show_project(self):
        name = "Deneme projesi" if self.project == DEMO else self.project.name
        self.project_label.set(f"Proje • {name}")

    def choose(self):
        selected = filedialog.askdirectory(title="Git proje klasörünü seç", initialdir=self.project, parent=self.root)
        if not selected:
            return
        result = command(["git", "rev-parse", "--show-toplevel"], selected)
        if result.returncode:
            messagebox.showerror("Proje seçimi", "Bir Git projesinin klasörünü seç.", parent=self.root)
            return
        self.project = Path(result.stdout.strip())
        self.approved = None
        self.apply_button.configure(state="disabled")
        self.show_project()
        self.write(f"Proje • {self.project}")

    def write(self, text):
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def send(self):
        if self.send_button.instate(["disabled"]):
            return
        prompt = self.prompt.get("1.0", "end-1c").strip()
        if not prompt:
            self.prompt.focus_set()
            return
        mode = self.mode.get()
        self.write(f"Sen → {mode}\n{prompt}")
        self.prompt.delete("1.0", "end")
        self.start(self.run, self.project, mode, prompt)

    def start(self, action, *args):
        self.state.set("Çalışıyor…")
        for control in (self.send_button, self.choose_button, self.apply_button):
            control.configure(state="disabled")
        def work():
            try:
                action(*args)
            except Exception as exc:
                self.events.put(("text", f"Görev tamamlanamadı. {exc}"))
            finally:
                self.events.put(("ready", None))
        threading.Thread(target=work, daemon=True).start()

    def run(self, project, mode, prompt):
        if mode == "Codex":
            result = command([CODEX, "exec", "--sandbox", "workspace-write", "-"], project, prompt)
            output = result.stdout.strip() or result.stderr.strip()
            self.events.put(("text", f"Codex\n{output or 'Yanıt alınamadı.'}"))
            return
        if mode == "Claude Code":
            result = command([CLAUDE, "-p", "--permission-mode", "acceptEdits", "--output-format", "json"], project, prompt)
            try:
                output = json.loads(result.stdout).get("result")
            except ValueError:
                output = result.stdout.strip() or result.stderr.strip()
            self.events.put(("text", f"Claude Code\n{output or 'Yanıt alınamadı.'}"))
            return
        launched = clodex(project, "task", "start", "--workspace", "git-worktree", "--", prompt)
        run_id = launched.get("run_id")
        if not run_id:
            raise RuntimeError(launched.get("error") or "Ortak görev başlatılamadı.")
        folder = Path(launched["artifacts_dir"])
        self.events.put(("text", "Ortak görev başladı."))
        seen = set()
        while True:
            run = clodex(project, "task", "get", run_id)["run"]
            trace = folder / "trace.jsonl"
            if trace.exists():
                for line in trace.read_text(encoding="utf-8", errors="replace").splitlines():
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    kind = event.get("event")
                    data = event.get("data", {})
                    if kind == "workspace.ready":
                        text = "Ayrı Git çalışma kopyası hazır."
                    elif kind == "command.start":
                        text = STAGES.get(data.get("name"))
                    elif kind == "command.complete" and data.get("name") == "claude-plan" and data.get("returncode") == 0:
                        text = "Claude planı tamamladı. Görev Codex'e geçiyor."
                    elif kind == "command.complete" and data.get("name") == "codex-build":
                        text = "Codex uygulama adımından döndü."
                    elif kind == "audit.verdict":
                        reviewer = "Claude" if str(data.get("reviewer_id")).startswith("claude") else "Codex"
                        verdict = "onayladı" if data.get("approved") else "düzeltme istedi"
                        text = f"{reviewer} incelemesi {verdict}."
                    else:
                        text = None
                    if text and line not in seen:
                        seen.add(line)
                        self.events.put(("text", text))
            if run["status"] not in ACTIVE:
                break
            time.sleep(1.5)
        if run["status"] == "approved":
            self.events.put(("approved", (project, run_id)))
            self.events.put(("text", "Ortak görev onaylandı. Değişikliği ana çalışma kopyasına almak için uygulama düğmesine basabilirsin."))
        else:
            detail = run.get("error") or run.get("status")
            self.events.put(("text", f"Ortak görev tamamlanamadı. {detail}"))
        for filename, agent in (("02-codex-implementation.md", "Codex"), ("05-agreement.json", "İnceleme")):
            report = folder / filename
            if report.exists():
                self.events.put(("text", f"{agent}\n{report.read_text(encoding='utf-8', errors='replace')[:5000]}"))
        self.events.put(("text", f"Görev kayıtları\n{folder}"))

    def apply(self):
        if self.approved:
            project, run_id = self.approved
            self.start(self.apply_patch, project, run_id)

    def apply_patch(self, project, run_id):
        result = clodex(project, "apply", run_id)
        self.events.put(("text", json.dumps(result, ensure_ascii=False, indent=2)))
        if result.get("status") == "applied":
            self.events.put(("approved", None))

    def pump(self):
        while True:
            try:
                kind, value = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "text":
                self.write(value)
            elif kind == "approved":
                self.approved = value
            elif kind == "ready":
                self.state.set("Hazır")
                self.send_button.configure(state="normal")
                self.choose_button.configure(state="normal")
                self.apply_button.configure(state="normal" if self.approved else "disabled")
        self.root.after(100, self.pump)

if __name__ == "__main__":
    if "--check" in sys.argv:
        for file in (PYTHON, BRIDGE, CLAUDE, CODEX):
            assert file.is_file(), file
        assert command(["git", "rev-parse", "--show-toplevel"], DEMO).returncode == 0
        print("Clodex panel dependencies and demo repository verified.")
    else:
        window = tk.Tk()
        Panel(window)
        window.mainloop()
