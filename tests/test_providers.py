import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from obliterated.procs import Jobs
from obliterated.providers import Request, claude, codex, local


def test_claude_parser_streams_text_and_tools(bus, events):
    stream = bus.stream("Claude")
    parser = claude.ClaudeParser(stream)
    lines = [
        {"type": "system", "subtype": "init"},
        {"type": "stream_event", "event": {"type": "content_block_start", "content_block": {"type": "text"}}},
        {"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Mer"}}},
        {"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "haba"}}},
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read", "input": {"file_path": "a.py"}}]}},
        {"type": "stream_event", "event": {"type": "content_block_start", "content_block": {"type": "text"}}},
        {"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Bitti"}}},
        {"type": "result", "result": "Bitti", "usage": {"input_tokens": 3, "output_tokens": 2}, "total_cost_usd": 0.01},
    ]
    for line in lines:
        parser.feed(json.dumps(line))
    parser.feed("not json")
    assert "".join(stream.text) == "Merhaba\n\nBitti"
    assert any(e.kind == "stream.tool" and e.body == "Read a.py" for e in events)
    assert parser.result["total_cost_usd"] == 0.01


def test_claude_args_readonly_and_write():
    provider = claude.Claude(exe="claude.exe")
    ro = provider.args(Request("p", cwd=".", readonly=True, system="S"))
    assert "plan" in ro and "--tools" in ro and ro[ro.index("--append-system-prompt") + 1] == "S"
    rw = provider.args(Request("p", cwd=".", model="opus"))
    assert "acceptEdits" in rw and rw[rw.index("--model") + 1] == "opus"
    # write mode must restrict the *available* tools and never offer a shell (no sandbox on Windows)
    tools = rw[rw.index("--tools") + 1].split(",")
    assert "Bash" not in tools and "PowerShell" not in tools and "Edit" in tools
    assert "--allowedTools" not in rw
    assert "--strict-mcp-config" in rw
    full = provider.args(Request("p", cwd=".", lean=False))
    assert "--strict-mcp-config" in full
    assert full[full.index("--disallowedTools") + 1] == "mcp__*"


def test_codex_effort_override():
    args = codex.Codex(exe="codex.exe").args(Request("p", cwd=".", effort="low"))
    assert args[args.index("-c") + 1] == 'model_reasoning_effort="low"'
    assert "-c" not in codex.Codex(exe="codex.exe").args(Request("p", cwd="."))


def test_claude_usage_counts_cache():
    usage = claude.normalize_usage({"input_tokens": 2, "cache_creation_input_tokens": 100,
                                    "cache_read_input_tokens": 50, "output_tokens": 7})
    assert usage == {"input_tokens": 152, "output_tokens": 7, "cached_tokens": 50}


def test_codex_parser(bus, events):
    stream = bus.stream("Codex")
    parser = codex.CodexParser(stream)
    for line in [
        {"type": "thread.started", "thread_id": "x"},
        {"type": "item.started", "item": {"type": "command_execution", "command": "pytest -q"}},
        {"type": "item.completed", "item": {"type": "command_execution", "command": "pytest -q", "exit_code": 1}},
        {"type": "item.completed", "item": {"type": "file_change", "changes": [{"path": "a.py", "kind": "update"}]}},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "Düzelttim."}},
        {"type": "turn.completed", "usage": {"input_tokens": 7, "output_tokens": 3}},
    ]:
        parser.feed(json.dumps(line))
    assert parser.messages == ["Düzelttim."]
    assert parser.usage["output_tokens"] == 3
    tools = [e.body for e in events if e.kind == "stream.tool"]
    assert "$ pytest -q" in tools and "update a.py" in tools and any("çıkış kodu 1" in t for t in tools)


def test_codex_web_flag_is_top_level():
    args = codex.Codex(exe="codex.exe").args(Request("p", cwd=".", readonly=True, web=True))
    assert args.index("--search") < args.index("exec")
    assert args[args.index("--sandbox") + 1] == "read-only"


def test_trim_history_keeps_newest():
    history = [{"role": "user", "content": "x" * 1000} for _ in range(40)]
    kept = local.trim_history(history, ctx=2048)
    assert 1 <= len(kept) <= 4 and kept[-1] is history[-1]


class _Ollama(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        if self.path.endswith("/ps"):  # model loaded with 25% of it on the CPU
            self.wfile.write(b'{"models":[{"name":"m:latest","size":1000,"size_vram":750}]}')
        else:
            self.wfile.write(b'{"version":"test"}')

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.payloads.append(payload)
        self.send_response(200)
        self.end_headers()
        for chunk in ({"message": {"content": "Sel"}}, {"message": {"content": "am"}},
                      {"done": True, "prompt_eval_count": 4, "eval_count": 2}):
            self.wfile.write((json.dumps(chunk) + "\n").encode())


def test_local_ollama_streams(bus, monkeypatch):
    server = HTTPServer(("127.0.0.1", 0), _Ollama)
    server.payloads = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(local, "OLLAMA", f"http://127.0.0.1:{server.server_port}/api/")
    try:
        stream = bus.stream("Yerel")
        reply = local.Local(ctx=4096).run(Request("selam", cwd=".", model="m:latest", system="kısa ol"), stream, Jobs())
    finally:
        server.shutdown()
    assert reply.text == "Selam" and reply.usage == {"input_tokens": 4, "output_tokens": 2}
    sent = server.payloads[0]
    assert sent["options"]["num_ctx"] == 4096 and sent["messages"][0]["role"] == "system" and sent["stream"]


def test_local_context_is_automatic_by_default_and_offload_is_reported(bus, events, monkeypatch):
    server = HTTPServer(("127.0.0.1", 0), _Ollama)
    server.payloads = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(local, "OLLAMA", f"http://127.0.0.1:{server.server_port}/api/")
    try:
        local.Local().run(Request("selam", cwd=".", model="m:latest"), bus.stream("Yerel"), Jobs())
    finally:
        server.shutdown()
    assert "options" not in server.payloads[0]  # Ollama sizes the context to the free GPU memory
    assert any(e.kind == "stream.tool" and "%25" in e.body for e in events)


def test_start_ollama_uses_tray_app_without_console_windows(tmp_path, monkeypatch):
    exe = tmp_path / "ollama.exe"
    exe.write_text("")
    (tmp_path / "ollama app.exe").write_text("")
    launched = []
    monkeypatch.setattr(local.config, "find_ollama", lambda: exe)
    monkeypatch.setattr(local, "ollama_running", lambda: bool(launched))
    monkeypatch.setattr(local.subprocess, "Popen", lambda args, **kw: launched.append((args, kw)))
    assert local.start_ollama(wait=1)
    assert launched[0][0] == [str(tmp_path / "ollama app.exe")]
    (tmp_path / "ollama app.exe").unlink()
    launched.clear()
    assert local.start_ollama(wait=1)
    args, kw = launched[0]
    assert args[1:] == ["serve"]
    assert not kw["creationflags"] & getattr(local.subprocess, "DETACHED_PROCESS", 0x8)  # detached = flashing windows
