"""OpenAI Codex CLI provider (codex exec --json)."""
from __future__ import annotations

import json
from pathlib import Path

from .. import config, mcp
from ..bus import Stream
from ..procs import Jobs
from .base import ProviderError, Reply, Request


class CodexParser:
    def __init__(self, stream: Stream) -> None:
        self.stream = stream
        self.messages: list[str] = []
        self.errors: list[str] = []
        self.usage: dict = {}
        self.completed = False  # turn.completed seen
        self.failed = False     # turn.failed seen ("error" events can be transient retries)

    def feed(self, line: str) -> None:
        try:
            event = json.loads(line)
        except ValueError:
            return
        kind = event.get("type")
        item = event.get("item") or {}
        itype = item.get("type")
        if kind == "item.started" and itype == "command_execution":
            self.stream.tool("$ " + str(item.get("command", ""))[:160])
        elif kind == "item.completed":
            if itype == "agent_message" and item.get("text"):
                if self.messages:
                    self.stream.delta("\n\n")
                self.messages.append(item["text"])
                self.stream.delta(item["text"])
            elif itype == "file_change":
                for change in item.get("changes", []):
                    self.stream.tool(f"{change.get('kind', 'değişiklik')} {change.get('path', '')}")
            elif itype == "command_execution" and item.get("exit_code") not in (0, None):
                self.stream.tool(f"  ↳ çıkış kodu {item.get('exit_code')}")
            elif itype == "web_search":
                self.stream.tool("web " + str(item.get("query", ""))[:140])
        elif kind == "turn.completed":
            self.completed = True
            self.usage = event.get("usage") or {}
        elif kind in ("error", "turn.failed"):
            self.failed = self.failed or kind == "turn.failed"
            error = event.get("error")
            self.errors.append(event.get("message") or (error.get("message") if isinstance(error, dict) else str(error)))


class Codex:
    name = "Codex"

    def __init__(self, exe: Path | None = None) -> None:
        self.exe = exe or config.find_codex()

    def available(self) -> bool:
        return bool(self.exe and Path(self.exe).exists())

    def args(self, request: Request) -> list:
        args = [self.exe]
        if request.web:
            args.append("--search")  # top-level flag: enables the native web_search tool
        args += ["exec", "--json", "--skip-git-repo-check", "--sandbox",
                 "read-only" if request.readonly else "workspace-write"]
        if request.lean:
            # Skip the user's config.toml (plugins, every MCP server) and the app features; keep the user's
            # model and sandbox choices. Measured: ~20% less context on every internal Codex turn.
            args.append("--ignore-user-config")
            for key, value in mcp.codex_carry().items():
                if (key == "model" and request.model) or (key == "model_reasoning_effort" and request.effort):
                    continue
                args += ["-c", f"{key}={mcp.toml_value(value)}"]
            for feature in mcp.CODEX_OFF:
                args += ["--disable", feature]
            for name, server in request.mcp.items():  # only the servers the user picked with /mcp
                server = {**server, "default_tools_approval_mode": "approve"}  # headless: nobody can approve
                args += ["-c", f"mcp_servers.{mcp.toml_key(name)}={mcp.toml_value(server)}"]
        if request.model:
            args += ["-m", request.model]
        if request.effort:
            args += ["-c", f'model_reasoning_effort="{request.effort}"']
        args.append("-")
        return args

    def run(self, request: Request, stream: Stream, jobs: Jobs) -> Reply:
        if not self.available():
            raise ProviderError("Codex CLI bulunamadı (codex.exe).")
        parser = CodexParser(stream)
        prompt = (request.system + "\n\n" + request.prompt) if request.system else request.prompt
        outcome: dict = {}
        for line in jobs.stream(self.name, self.args(request), prompt, request.cwd, outcome=outcome):
            parser.feed(line)
        text = "\n\n".join(parser.messages).strip()
        if parser.failed or outcome.get("code") or not parser.completed or not text:
            detail = (parser.errors[-1] if parser.errors else "") or outcome.get("stderr", "")[-600:]
            raise ProviderError("Codex başarısız oldu" + (f": {detail}" if detail else ".")
                                + (f"\nSon mesaj: {text[-400:]}" if text else ""))
        usage = {"input_tokens": parser.usage.get("input_tokens", 0), "output_tokens": parser.usage.get("output_tokens", 0),
                 "cached_tokens": parser.usage.get("cached_input_tokens", 0)}
        return Reply(text, usage)
