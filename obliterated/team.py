"""The team: runs one agent turn with persona, per-agent settings, streaming and metering."""
from __future__ import annotations

from pathlib import Path

from . import persona
from .bus import Bus
from .procs import Jobs
from .providers import Claude, Codex, Local, Provider, ProviderError, Reply, Request
from .store import Store

AGENTS = ("Claude", "Codex", "Yerel")


class Team:
    def __init__(self, bus: Bus, store: Store, project: Path, providers: dict[str, Provider] | None = None) -> None:
        self.bus, self.store, self.project = bus, store, project
        self.jobs = Jobs()
        self.providers: dict[str, Provider] = providers or {"Claude": Claude(), "Codex": Codex(), "Yerel": Local()}

    def local_model(self) -> str:
        return self.store.get("local", "")

    def ask(self, actor: str, prompt: str, *, readonly: bool = False, cwd: Path | None = None, label: str = "",
            history: list[dict] | None = None, web: bool = False, model: str | None = None,
            audience: str = "user") -> Reply:
        """audience: "team" when the reply goes to another agent (English), "user" when it is for the user (Turkish)."""
        provider = self.providers[actor]
        if actor == "Yerel":
            model = model or self.local_model()
            provider.ctx = int(self.store.get("local_ctx") or 0)
        else:
            model = model if model is not None else self.store.get("model_" + actor)
        system = persona.system_for(actor, self.store.flag("persona", True), self.store.get("role_" + actor), audience)
        # resolve() expands Windows 8.3 short names (KURODM~1); Claude's permission check rejects them
        request = Request(prompt, Path(cwd or self.project).resolve(), readonly or self.store.get("access") == "oku", model or "",
                          system, history or [], web, self.store.get("effort_" + actor),
                          self.store.flag("tasarruf", True))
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
        self.bus.agent(actor, "hazır")
        return reply
