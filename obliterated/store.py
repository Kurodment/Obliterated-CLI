"""SQLite store: sessions, messages, settings, token usage and the agent board."""
from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from pathlib import Path

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions(id INTEGER PRIMARY KEY,project TEXT,created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,session INTEGER,actor TEXT,body TEXT,label TEXT,channel TEXT,
    stamp TEXT DEFAULT (time('now','localtime')));
CREATE TABLE IF NOT EXISTS settings(project TEXT,name TEXT,value TEXT,PRIMARY KEY(project,name));
CREATE TABLE IF NOT EXISTS usage(project TEXT,actor TEXT,input INTEGER,output INTEGER);
CREATE TABLE IF NOT EXISTS board(id INTEGER PRIMARY KEY,session INTEGER,run TEXT,sender TEXT,recipient TEXT,topic TEXT,
    body TEXT,stamp TEXT DEFAULT (time('now','localtime')));
CREATE INDEX IF NOT EXISTS by_session ON messages(session,id);
CREATE INDEX IF NOT EXISTS board_by_session ON board(session,id);
"""

MIGRATIONS = (
    "ALTER TABLE usage ADD COLUMN cost REAL DEFAULT 0",
    "ALTER TABLE usage ADD COLUMN session INTEGER",
    "ALTER TABLE usage ADD COLUMN cached INTEGER DEFAULT 0",
)


class Store:
    def __init__(self, project: Path, path: Path | None = None) -> None:
        config.ensure_data()
        self.key = os.path.normcase(str(Path(project).resolve()))
        self.path = path or config.DATA / "history.sqlite3"
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(SCHEMA)
            for statement in MIGRATIONS:  # v1.0 databases lack these columns
                try:
                    db.execute(statement)
                except sqlite3.OperationalError:
                    pass
            db.commit()
        rows = self.query("SELECT id FROM sessions WHERE project=? ORDER BY id DESC LIMIT 1", self.key)
        self.session = rows[0][0] if rows else self.new()

    def query(self, sql: str, *params):
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            cur = db.execute(sql, params)
            return cur.fetchall() if cur.description else cur.lastrowid

    def new(self) -> int:
        self.session = self.query("INSERT INTO sessions(project) VALUES(?)", self.key)
        return self.session

    def put(self, name: str, value: str) -> None:
        self.query("INSERT OR REPLACE INTO settings VALUES(?,?,?)", self.key, name, value)

    def get(self, name: str, default: str = "") -> str:
        rows = self.query("SELECT value FROM settings WHERE project=? AND name=?", self.key, name)
        return rows[0][0] if rows and rows[0][0] is not None else default

    def flag(self, name: str, default: bool = False) -> bool:
        return self.get(name, "aç" if default else "kapa") == "aç"

    def log(self, actor: str, body: str, label: str, channel: str | None) -> None:
        self.query("INSERT INTO messages(session,actor,body,label,channel) VALUES(?,?,?,?,?)",
                   self.session, actor, body, label, channel)

    def recent(self, limit: int = 80):
        return self.query("SELECT actor,body,label,channel,stamp FROM messages WHERE session=? ORDER BY id DESC LIMIT ?",
                          self.session, limit)[::-1]

    def sessions(self) -> str:
        rows = self.query("""SELECT s.id,datetime(s.created,'localtime'),(SELECT substr(body,1,54) FROM messages
            WHERE session=s.id AND actor='Sen' ORDER BY id LIMIT 1) FROM sessions s
            WHERE project=? ORDER BY s.id DESC LIMIT 20""", self.key)
        return "\n".join(f"{i}  {date}   {title or 'Boş oturum'}" for i, date, title in rows)

    def select(self, ident: str) -> None:
        if not str(ident).isdecimal() or not self.query("SELECT 1 FROM sessions WHERE project=? AND id=?", self.key, ident):
            raise ValueError("Bu projede böyle bir oturum yok. /geçmiş ile listele.")
        self.session = int(ident)

    def meter(self, actor: str, usage: dict, cost: float = 0.0) -> None:
        self.query("INSERT INTO usage(project,actor,input,output,cost,session,cached) VALUES(?,?,?,?,?,?,?)", self.key,
                   actor, int(usage.get("input_tokens", 0) or 0), int(usage.get("output_tokens", 0) or 0),
                   float(cost or 0), self.session, int(usage.get("cached_tokens", 0) or 0))

    def stats(self) -> str:
        rows = self.query("SELECT actor,sum(input),sum(output),count(*),sum(cost),sum(cached) FROM usage WHERE project=? "
                          "GROUP BY actor", self.key)
        lines = []
        for actor, i, o, n, cost, cached in rows:
            line = (f"{actor:8} {(i or 0) - (cached or 0):>9,} yeni giriş (+{cached or 0:,} önbellek)  "
                    f"{o or 0:>8,} çıkış  {n} çağrı")
            if cost:
                line += f"  ~${cost:.3f}"
            lines.append(line)
        return "\n".join(lines) or "Henüz ölçülen çağrı yok."

    def totals(self) -> tuple[int, int, int]:
        """(new input, output, cached input) tokens of this session. Cached input is re-sent context that the
        providers bill at a fraction of the price, so it is shown apart instead of inflating the input count."""
        rows = self.query("SELECT sum(input),sum(output),sum(cached) FROM usage WHERE project=? AND session=?",
                          self.key, self.session)
        total, out, cached = (rows[0][0] or 0, rows[0][1] or 0, rows[0][2] or 0) if rows else (0, 0, 0)
        return total - cached, out, cached

    def post(self, run: str, sender: str, recipient: str, topic: str, body: str) -> None:
        self.query("INSERT INTO board(session,run,sender,recipient,topic,body) VALUES(?,?,?,?,?,?)",
                   self.session, run, sender, recipient, topic, body)

    def board(self, limit: int = 30):
        return self.query("SELECT sender,recipient,topic,body,stamp,run FROM board WHERE session=? ORDER BY id DESC LIMIT ?",
                          self.session, limit)[::-1]
