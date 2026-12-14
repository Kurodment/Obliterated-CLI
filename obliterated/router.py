"""Optional local-model router (P3). Off by default; toggle with /yönlendir aç|kapa.

When on, the user's local model (free) does the cheap work:
  - classify a DUO request: is it a question (single agent is enough), a coding task (DUO),
    or a request that needs an unfiltered model (send to the local model)
  - summarize long conversation context before it is sent to paid agents
If the local model is not reachable, everything falls back to the normal path.
"""
from __future__ import annotations

from dataclasses import dataclass

from .collab import extract_json
from .procs import Jobs
from .providers.local import Local
from .store import Store

CLASSIFY = """Classify the user's request (it may be in Turkish). Return only JSON:
{{"route": "duo" | "claude" | "codex" | "yerel", "reason": "short reason in English"}}
- duo: needs code written or changed; planning + implementation + review
- claude: architecture, design, explanation or review question (no code changes)
- codex: one small technical job, a command, a quick fix
- yerel: content cloud models may refuse (needs an unfiltered answer), or simple chat
Request: {text}"""

SUMMARIZE = """Summarize this team conversation in English in at most 12 bullet points. Keep the decisions,
file names and open problems needed for the next task:
{text}"""


@dataclass
class Route:
    target: str
    reason: str = ""


class Router:
    def __init__(self, store: Store, jobs: Jobs, local: Local | None = None) -> None:
        self.store, self.jobs = store, jobs
        self.local = local or Local()
        self.failed = False

    @property
    def enabled(self) -> bool:
        return self.store.flag("router", False) and bool(self.store.get("local"))

    def _ask(self, prompt: str) -> str | None:
        try:
            return self.local.complete(self.store.get("local"), prompt, self.jobs,
                                       system="You are a terse classifier and summarizer. Answer in English.")
        except Exception:
            self.failed = True
            return None

    def classify(self, text: str) -> Route | None:
        if not self.enabled:
            return None
        reply = self._ask(CLASSIFY.format(text=text[:4000]))
        data = extract_json(reply or "") or {}
        target = str(data.get("route", "")).lower()
        if target not in ("duo", "claude", "codex", "yerel"):
            return None
        if target == "yerel" and not self.store.flag("router_local", True):
            return None
        return Route(target, str(data.get("reason", ""))[:200])

    def compress(self, context: list[str], limit: int = 6000) -> str:
        joined = "\n".join(context)
        if len(joined) <= limit or not self.enabled:
            return "\n".join(context[-6:])[-limit:]
        summary = self._ask(SUMMARIZE.format(text=joined[-24000:]))
        return summary.strip() if summary else "\n".join(context[-6:])[-limit:]
