"""The user's MCP servers and Codex settings, read from the agents' own config files.

Obliterated runs both agents lean: no MCP servers, plugins or app features unless the user picks a
server with /mcp. Only the picked servers are passed through, to the agents the user named.
"""
from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

HOME = Path.home()
CLAUDE_FILE = HOME / ".claude.json"
CODEX_FILE = HOME / ".codex/config.toml"
# Settings from the user's Codex config that keep meaning in a lean run (model choice, sandbox mode).
CODEX_CARRY = ("model", "model_reasoning_effort", "service_tier")
# Codex app features that add tool schemas to every turn and are useless in a headless run.
CODEX_OFF = ("apps", "browser_use", "browser_use_external", "computer_use")


def _codex_config() -> dict:
    try:
        return tomllib.loads(CODEX_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def claude_servers() -> dict[str, dict]:
    """User-level servers first, then project-level ones (first definition of a name wins)."""
    try:
        data = json.loads(CLAUDE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    servers = dict(data.get("mcpServers") or {})
    for project in (data.get("projects") or {}).values():
        for name, server in ((project or {}).get("mcpServers") or {}).items():
            servers.setdefault(name, server)
    return {k: v for k, v in servers.items() if isinstance(v, dict)}


def codex_servers() -> dict[str, dict]:
    servers = _codex_config().get("mcp_servers") or {}
    return {k: v for k, v in servers.items() if isinstance(v, dict) and v.get("enabled", True)}


def codex_carry() -> dict:
    data = _codex_config()
    carried = {k: data[k] for k in CODEX_CARRY if isinstance(data.get(k), (str, int, float, bool))}
    sandbox = (data.get("windows") or {}).get("sandbox")
    if isinstance(sandbox, str):
        carried["windows.sandbox"] = sandbox
    return carried


def find(name: str) -> str | None:
    """Case-insensitive server name lookup across both agents' configs."""
    for known in {**codex_servers(), **claude_servers()}:
        if known.lower() == name.lower():
            return known
    return None


BARE_KEY = re.compile(r"^[A-Za-z0-9_-]+$")


def toml_value(value) -> str:
    """Inline TOML for the plain values MCP definitions use (strings, numbers, lists, tables)."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value)  # a JSON string is a valid TOML basic string
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(toml_value(v) for v in value) + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(f"{toml_key(k)} = {toml_value(v)}" for k, v in value.items()) + "}"
    raise ValueError(f"desteklenmeyen MCP ayarı: {value!r}")


def toml_key(key: str) -> str:
    return key if BARE_KEY.match(key) else json.dumps(key)
