"""Common provider interface.

Every provider turns (prompt, options) into a streamed reply: it pushes text and tool lines
into a bus Stream while running and returns a Reply at the end. Orchestrators only use this
interface, so adding a provider never touches the collaboration logic.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from ..bus import Stream
from ..procs import Jobs


@dataclass
class Request:
    prompt: str
    cwd: Path
    readonly: bool = False
    model: str = ""
    system: str = ""
    history: list[dict] = field(default_factory=list)  # only used by chat-style (local) providers
    web: bool = False
    effort: str = ""  # reasoning effort override (Codex), e.g. "low" to save quota
    lean: bool = True  # skip the user's MCP servers, global settings and skills (much cheaper)
    mcp: dict = field(default_factory=dict)  # MCP servers the user picked for this agent: name -> definition


@dataclass
class Reply:
    text: str
    usage: dict = field(default_factory=dict)
    cost: float = 0.0


class ProviderError(RuntimeError):
    pass


class Provider(Protocol):
    name: str

    def available(self) -> bool: ...

    def run(self, request: Request, stream: Stream, jobs: Jobs) -> Reply: ...
