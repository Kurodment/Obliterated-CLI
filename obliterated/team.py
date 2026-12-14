"""The team: runs one agent turn with persona, per-agent settings, streaming and metering."""
from __future__ import annotations

import json
import threading
from pathlib import Path

from . import mcp, persona
from .bus import Bus
from .procs import Jobs
from .providers import Claude, Codex, Local, Provider, ProviderError, Reply, Request
from .store import Store

AGENTS = ("Claude", "Codex", "Yerel")
NOTE_HEADER = ("Notes the user sent while you work (they may be in Turkish; follow them, they override earlier "
               "instructions where they conflict):")


class Team:
    def __init__(self, bus: Bus, store: Store, project: Path, providers: dict[str, Provider] | None = None) -> None:
        self.bus, self.store, self.project = bus, store, project
        self.jobs = Jobs()
        self.providers: dict[str, Provider] = providers or {"Claude": Claude(), "Codex": Codex(), "Yerel": Local()}
        self.lock = threading.Lock()
        self.spent = 0.0  # reported cost (USD) of the current task; only Claude reports one
        self.inbox: dict[str, list[str]] = {}  # user notes waiting for an agent's next turn

    def reset(self) -> None:
        """Start of a new task: clear stop flags, the spend counter and undelivered notes."""
        self.jobs.reset()
        with self.lock:
            self.spent = 0.0
            self.inbox.clear()

    def intervene(self, actor: str, note: str) -> None:
        with self.lock:
            self.inbox.setdefault(actor, []).append(note)

    def undelivered(self) -> dict[str, list[str]]:
        with self.lock:
            return {actor: list(notes) for actor, notes in self.inbox.items() if notes}

    def mcp_for(self, actor: str) -> dict:
        """The MCP servers the user picked for this agent (/mcp), never in read-only access (/izin oku)."""
        if actor not in ("Claude", "Codex") or self.store.get("access") == "oku":
            return {}
        chosen = selected_mcp(self.store)
        names = [name for name, actors in chosen.items() if actor in actors]
        if not names:
            return {}
        defined = mcp.claude_servers() if actor == "Claude" else mcp.codex_servers()
        return {name: defined[name] for name in names if name in defined}

    def budget(self) -> float:
        try:
            return max(float(self.store.get("budget") or 0), 0.0)
        except ValueError:
            return 0.0

    def local_model(self) -> str:
        return self.store.get("local", "")

    def ask(self, actor: str, prompt: str, *, readonly: bool = False, cwd: Path | None = None, label: str = "",
            history: list[dict] | None = None, web: bool = False, model: str | None = None,
            audience: str = "user") -> Reply:
        """audience: "team" when the reply goes to another agent (English), "user" when it is for the user (Turkish)."""
        provider = self.providers[actor]
        limit = self.budget()
        with self.lock:
            if limit and self.spent >= limit:
                raise ProviderError(f"Bütçe doldu: bu görevde ~${self.spent:.2f} harcandı (sınır ${limit:.2f}). "
                                    "/bütçe ile sınırı değiştir.")
            notes = self.inbox.pop(actor, [])
        if notes:
            prompt = NOTE_HEADER + "\n" + "\n".join("- " + n for n in notes) + "\n\n" + prompt
        if actor == "Yerel":
            model = model or self.local_model()
            provider.ctx = int(self.store.get("local_ctx") or 0)
        else:
            model = model if model is not None else self.store.get("model_" + actor)
        system = persona.system_for(actor, self.store.flag("persona", True), self.store.get("role_" + actor), audience)
        # resolve() expands Windows 8.3 short names (KURODM~1); Claude's permission check rejects them
        request = Request(prompt, Path(cwd or self.project).resolve(), readonly or self.store.get("access") == "oku", model or "",
                          system, history or [], web, self.store.get("effort_" + actor),
                          self.store.flag("tasarruf", True), self.mcp_for(actor))
        self.bus.agent(actor, label or "çalışıyor")
        stream = self.bus.stream(actor, label)
        try:
            reply = provider.run(request, stream, self.jobs)
        except Exception as exc:
            stream.end(str(exc), error=True)
            self.bus.agent(actor, "hata")
            if isinstance(exc, ProviderError) or exc.__class__.__name__ == "Stopped":
                raise
            raise ProviderError(f"{actor}: {exc}") from exc
        shown = "".join(stream.text).strip() or reply.text
        stream.end(shown)
        if reply.usage or reply.cost:
            self.store.meter(actor, reply.usage, reply.cost)
        with self.lock:
            self.spent += float(reply.cost or 0)
        self.bus.agent(actor, "hazır")
        return reply


def selected_mcp(store: Store) -> dict[str, list[str]]:
    try:
        data = json.loads(store.get("mcp") or "{}")
    except ValueError:
        return {}
    return {str(k): [a for a in v if a in ("Claude", "Codex")] for k, v in data.items() if isinstance(v, list)}
