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

CLASSIFY = """Kullanıcı isteğini sınıflandır. Yalnızca JSON döndür:
{{"route": "duo" | "claude" | "codex" | "yerel", "reason": "kısa gerekçe"}}
- duo: kod yazma/değiştirme gerektiren, planlama + uygulama + inceleme isteyen iş
- claude: mimari, tasarım, açıklama, inceleme sorusu (kod yazmadan)
- codex: tek ve küçük teknik iş, komut, hızlı düzeltme
- yerel: bulut modellerinin reddedebileceği, filtresiz yanıt gerektiren içerik veya basit sohbet
İstek: {text}"""

SUMMARIZE = """Aşağıdaki ekip konuşmasını, sonraki görev için gereken kararları, dosya adlarını ve açık
sorunları koruyarak en fazla 12 maddede özetle:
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
            return self.local.complete(self.store.get("local"), prompt, self.jobs)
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
