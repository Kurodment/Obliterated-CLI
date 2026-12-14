"""Thread-safe event bus. Agents and orchestrators publish; the UI and the store subscribe.

Event kinds:
  message       a complete message from an actor
  stream.start  an actor starts a streamed message (stream id in `stream`)
  stream.delta  more text for that stream
  stream.tool   the actor used a tool (one line, shown inside the stream)
  stream.end    the stream finished; `body` holds the final text
  board         agent-to-agent message: meta has sender, to, topic
  agent         agent state for the dashboard: actor + body (state text)
  phase         the current phase of the running job
  notify        a short toast
"""
from __future__ import annotations

import itertools
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

_ids = itertools.count(1)


@dataclass
class Event:
    kind: str
    actor: str = "Sistem"
    body: str = ""
    label: str = ""
    stream: int | None = None
    meta: dict[str, Any] = field(default_factory=dict)
    stamp: float = field(default_factory=time.time)


Handler = Callable[[Event], None]


class Bus:
    def __init__(self) -> None:
        self._handlers: list[Handler] = []
        self._lock = threading.Lock()

    def subscribe(self, handler: Handler) -> Callable[[], None]:
        with self._lock:
            self._handlers.append(handler)

        def unsubscribe() -> None:
            with self._lock:
                if handler in self._handlers:
                    self._handlers.remove(handler)
        return unsubscribe

    def publish(self, event: Event) -> Event:
        with self._lock:
            handlers = list(self._handlers)
        for handler in handlers:
            try:
                handler(event)
            except Exception:  # a broken subscriber must never stop an agent
                pass
        return event

    # Convenience helpers -------------------------------------------------
    def say(self, actor: str, body: str, label: str = "", **meta: Any) -> Event:
        return self.publish(Event("message", actor, str(body), label, meta=meta))

    def board(self, sender: str, to: str, topic: str, body: str) -> Event:
        return self.publish(Event("board", sender, body, topic, meta={"sender": sender, "to": to, "topic": topic}))

    def agent(self, actor: str, state: str) -> Event:
        return self.publish(Event("agent", actor, state))

    def phase(self, text: str) -> Event:
        return self.publish(Event("phase", "Sistem", text))

    def notify(self, text: str) -> Event:
        return self.publish(Event("notify", "Sistem", text))

    def stream(self, actor: str, label: str = "") -> "Stream":
        return Stream(self, actor, label)


class Stream:
    """Context for one streamed message."""

    def __init__(self, bus: Bus, actor: str, label: str) -> None:
        self.bus, self.actor, self.label = bus, actor, label
        self.id = next(_ids)
        self.text: list[str] = []
        self.closed = False
        bus.publish(Event("stream.start", actor, "", label, self.id))

    def delta(self, text: str) -> None:
        if text:
            self.text.append(text)
            self.bus.publish(Event("stream.delta", self.actor, text, self.label, self.id))

    def tool(self, text: str) -> None:
        self.bus.publish(Event("stream.tool", self.actor, text, self.label, self.id))

    def end(self, final: str | None = None, error: bool = False) -> str:
        if self.closed:
            return final or "".join(self.text)
        self.closed = True
        body = final if final is not None else "".join(self.text)
        self.bus.publish(Event("stream.end", self.actor, body, self.label, self.id, {"error": error}))
        return body
