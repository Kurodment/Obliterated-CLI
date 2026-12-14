"""Claude Code CLI provider (claude -p, stream-json)."""
from __future__ import annotations

import json
from pathlib import Path

from .. import config
from ..bus import Stream
from ..procs import Jobs
from .base import ProviderError, Reply, Request

READONLY_TOOLS = "Read,Grep,Glob,WebSearch,WebFetch"
# Claude Code has no sandbox on Windows. `--tools` limits built-in tools (unlike --allowedTools,
# which only pre-approves), so write mode gets file tools and no shell. MCP tools are denied separately.
# Tests and commands run in Codex's sandbox instead.
WRITE_TOOLS = "Read,Edit,Write,MultiEdit,Grep,Glob"
NO_HOOKS = '{"disableAllHooks": true}'


def short_tool(name: str, data: dict) -> str:
    for key in ("command", "file_path", "path", "pattern", "url", "query"):
        if data.get(key):
            return f"{name} {str(data[key])[:140]}"
    return name


class ClaudeParser:
    """Turns stream-json lines into stream calls. Kept separate so it can be unit-tested."""

    def __init__(self, stream: Stream) -> None:
        self.stream = stream
        self.result: dict | None = None
        self.started_text = False

    def feed(self, line: str) -> None:
        try:
            event = json.loads(line)
        except ValueError:
            return
        kind = event.get("type")
        if kind == "stream_event":
            inner = event.get("event", {})
            if inner.get("type") == "content_block_start" and inner.get("content_block", {}).get("type") == "text":
                if self.started_text:
                    self.stream.delta("\n\n")
            elif inner.get("type") == "content_block_delta":
                delta = inner.get("delta", {})
                if delta.get("type") == "text_delta":
                    self.started_text = True
                    self.stream.delta(delta.get("text", ""))
        elif kind == "assistant":
            for block in event.get("message", {}).get("content", []):
                if block.get("type") == "tool_use":
                    self.stream.tool(short_tool(block.get("name", "tool"), block.get("input") or {}))
        elif kind == "result":
            self.result = event


class Claude:
    name = "Claude"

    def __init__(self, exe: Path | None = None) -> None:
        self.exe = exe or config.find_claude()

    def available(self) -> bool:
        return bool(self.exe and Path(self.exe).exists())

    def args(self, request: Request) -> list:
        args = [self.exe, "-p", "--output-format", "stream-json", "--verbose", "--include-partial-messages",
                "--permission-mode", "plan" if request.readonly else "acceptEdits"]
        args += ["--tools", READONLY_TOOLS if request.readonly else WRITE_TOOLS]
        # Agents run unsandboxed on Windows: never load MCP servers (they may execute commands) and never run
        # hooks from settings files (a cloned repo's .claude/settings.json could start commands).
        args += ["--strict-mcp-config", "--settings", NO_HOOKS]
        if request.mcp:  # only the servers the user picked with /mcp, pre-approved (nobody can approve headless)
            args += ["--mcp-config", json.dumps({"mcpServers": request.mcp})]
            args += ["--allowedTools", ",".join("mcp__" + name for name in request.mcp)]
        else:
            args += ["--disallowedTools", "mcp__*"]
        if request.lean:
            # Measured: a trivial call drops from ~60k context tokens ($0.49) to ~8k ($0.03).
            args += ["--setting-sources", "project", "--disable-slash-commands"]
        if request.model:
            args += ["--model", request.model]
        if request.system:
            args += ["--append-system-prompt", request.system]
        return args

    def run(self, request: Request, stream: Stream, jobs: Jobs) -> Reply:
        if not self.available():
            raise ProviderError("Claude Code CLI bulunamadı (claude.exe).")
        parser = ClaudeParser(stream)
        outcome: dict = {}
        for line in jobs.stream(self.name, self.args(request), request.prompt, request.cwd, outcome=outcome):
            parser.feed(line)
        result = parser.result or {}
        text = (result.get("result") or "").strip()
        if result.get("is_error") or outcome.get("code") or not result:
            raise ProviderError(text or result.get("api_error") or outcome.get("stderr", "")[-600:]
                                or "Claude yanıt vermedi.")
        if not text:
            text = "".join(parser.stream.text).strip()
        if not text:
            raise ProviderError("Claude boş yanıt verdi.")
        return Reply(text, normalize_usage(result.get("usage") or {}), float(result.get("total_cost_usd") or 0))


def normalize_usage(usage: dict) -> dict:
    """Claude reports cached prompt tokens separately; count them as input so the meter is honest."""
    total = sum(int(usage.get(k) or 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
    return {"input_tokens": total, "output_tokens": int(usage.get("output_tokens") or 0),
            "cached_tokens": int(usage.get("cache_read_input_tokens") or 0)}
