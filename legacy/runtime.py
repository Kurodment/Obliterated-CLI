import json
import os
import sqlite3
import subprocess
import threading
from pathlib import Path
from contextlib import closing

DATA = Path(os.environ.get("OBLITERATED_DATA", Path(os.environ["LOCALAPPDATA"])/"Obliterated"))
DATA.mkdir(parents=True,exist_ok=True)
VERSION="1.0.0"

class Store:
    def __init__(self,project):
        self.key=os.path.normcase(str(project.resolve()))
        self.path=DATA/"history.sqlite3"
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS sessions(id INTEGER PRIMARY KEY,project TEXT,created TEXT DEFAULT CURRENT_TIMESTAMP);
                CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,session INTEGER,actor TEXT,body TEXT,label TEXT,channel TEXT,stamp TEXT DEFAULT (time('now','localtime')));
                CREATE TABLE IF NOT EXISTS settings(project TEXT,name TEXT,value TEXT,PRIMARY KEY(project,name));
                CREATE TABLE IF NOT EXISTS usage(project TEXT,actor TEXT,input INTEGER,output INTEGER);
                CREATE INDEX IF NOT EXISTS by_session ON messages(session,id);
            """)
        rows=self.query("SELECT id FROM sessions WHERE project=? ORDER BY id DESC LIMIT 1",self.key)
        self.session=rows[0][0] if rows else self.new()

    def query(self,sql,*params):
        with closing(sqlite3.connect(self.path,timeout=10)) as db,db:
            cur=db.execute(sql,params)
            return cur.fetchall() if cur.description else cur.lastrowid

    def new(self):
        self.session=self.query("INSERT INTO sessions(project) VALUES(?)",self.key)
        return self.session

    def put(self,name,value):
        self.query("INSERT OR REPLACE INTO settings VALUES(?,?,?)",self.key,name,value)

    def get(self,name,default=""):
        rows=self.query("SELECT value FROM settings WHERE project=? AND name=?",self.key,name)
        return rows[0][0] if rows else default

    def log(self,actor,body,label,channel):
        self.query("INSERT INTO messages(session,actor,body,label,channel) VALUES(?,?,?,?,?)",self.session,actor,body,label,channel)

    def recent(self):
        return self.query("SELECT actor,body,label,channel,stamp FROM messages WHERE session=? ORDER BY id DESC LIMIT 80",self.session)[::-1]

    def sessions(self):
        rows=self.query("""SELECT s.id,datetime(s.created,'localtime'),(SELECT substr(body,1,54) FROM messages
            WHERE session=s.id AND actor='Sen' ORDER BY id LIMIT 1) FROM sessions s
            WHERE project=? ORDER BY s.id DESC LIMIT 20""",self.key)
        return "\n".join(f"{i}  {date}   {title or 'Boş oturum'}" for i,date,title in rows)

    def select(self,ident):
        if not self.query("SELECT 1 FROM sessions WHERE project=? AND id=?",self.key,ident):
            raise ValueError("Bu projede böyle bir oturum yok.")
        self.session=int(ident)

    def meter(self,actor,usage):
        self.query("INSERT INTO usage VALUES(?,?,?,?)",self.key,actor,usage.get("input_tokens",0),usage.get("output_tokens",0))

    def stats(self):
        rows=self.query("SELECT actor,sum(input),sum(output),count(*) FROM usage WHERE project=? GROUP BY actor",self.key)
        return "\n".join(f"{a}   {i:,} giriş   {o:,} çıkış   {n} çağrı" for a,i,o,n in rows) or "Henüz ölçülen çağrı yok."

class Jobs:
    def __init__(self):
        self.stop=threading.Event()
        self.running={}
        self.lock=threading.Lock()
        self.run_id=None
        self.cancelled=set()

    def cancel(self,actor=None):
        if actor is None:
            self.stop.set()
        with self.lock:
            if actor:
                self.cancelled.add(actor)
            for name,proc in self.running.items():
                if (actor is None or actor==name) and proc.poll() is None:
                    subprocess.run(["taskkill","/PID",str(proc.pid),"/T","/F"],capture_output=True,creationflags=subprocess.CREATE_NO_WINDOW)

    def invoke(self,actor,args,text):
        with self.lock:
            if self.stop.is_set() or actor in self.cancelled:
                raise RuntimeError("Durduruldu.")
            proc=subprocess.Popen(args,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                encoding="utf-8",errors="replace",creationflags=subprocess.CREATE_NO_WINDOW)
            self.running[actor]=proc
        try:
            stdout,stderr=proc.communicate(text)
            if self.stop.is_set() or actor in self.cancelled:
                raise RuntimeError("Durduruldu.")
            return subprocess.CompletedProcess(args,proc.returncode,stdout,stderr)
        finally:
            with self.lock:
                self.running.pop(actor,None)

def tools_info():
    import tomllib
    entries=[]
    codex=Path.home()/".codex/config.toml"
    claude=Path.home()/".claude.json"
    if codex.exists():
        config=tomllib.loads(codex.read_text(encoding="utf-8"))
        entries.append("Codex MCP • "+", ".join(k for k,v in config.get("mcp_servers",{}).items() if v.get("enabled",True)))
        entries.append("Eklentiler • "+", ".join(k.split("@")[0] for k,v in config.get("plugins",{}).items() if v.get("enabled")))
    if claude.exists():
        entries.append("Claude MCP • "+", ".join(json.loads(claude.read_text(encoding="utf-8")).get("mcpServers",{})))
    return "\n".join(entries)
