"""Lean Codex runs, /mcp server selection and the honest token meter."""
import json
import tomllib

from test_controller import fake_team_factory, messages

from obliterated import mcp
from obliterated.controller import Controller
from obliterated.providers import Request, claude, codex
from obliterated.store import Store

ROBLOX = {"command": "cmd.exe", "args": ["/c", "cd /d %LOCALAPPDATA%\\Roblox && .\\mcp.bat"]}


def write_configs(folder):
    (folder / "config.toml").write_text(
        'model = "gpt-x"\nmodel_reasoning_effort = "medium"\nservice_tier = "priority"\n[windows]\nsandbox = "elevated"\n'
        '[mcp_servers.Roblox_Studio]\ncommand = "cmd.exe"\nargs = ["/c", "cd /d %LOCALAPPDATA%\\\\Roblox && .\\\\mcp.bat"]\n'
        '[mcp_servers.blender]\ncommand = "uvx"\n[plugins."browser@openai"]\nenabled = true\n', encoding="utf-8")
    (folder / "claude.json").write_text(json.dumps({
        "mcpServers": {"sculta": {"type": "stdio", "command": "s.exe"}},
        "projects": {"C:/x": {"mcpServers": {"Roblox_Studio": {"type": "stdio", **ROBLOX}}}}}), encoding="utf-8")


def test_lean_codex_skips_user_config_but_keeps_model(no_user_agent_config):
    write_configs(no_user_agent_config)
    args = codex.Codex(exe="codex.exe").args(Request("p", cwd="."))
    assert "--ignore-user-config" in args and args.count("--disable") == len(mcp.CODEX_OFF)
    overrides = [args[i + 1] for i, a in enumerate(args) if a == "-c"]
    assert 'model="gpt-x"' in overrides and 'windows.sandbox="elevated"' in overrides
    assert not any("mcp_servers" in o for o in overrides)
    # an explicit effort wins over the carried one
    effort = codex.Codex(exe="codex.exe").args(Request("p", cwd=".", effort="low"))
    assert 'model_reasoning_effort="medium"' not in effort and 'model_reasoning_effort="low"' in effort
    assert "--ignore-user-config" not in codex.Codex(exe="codex.exe").args(Request("p", cwd=".", lean=False))


def test_codex_mcp_override_is_valid_toml():
    args = codex.Codex(exe="codex.exe").args(Request("p", cwd=".", mcp={"Roblox_Studio": ROBLOX}))
    override = next(args[i + 1] for i, a in enumerate(args) if a == "-c" and args[i + 1].startswith("mcp_servers."))
    key, _, value = override.partition("=")
    parsed = tomllib.loads(f"v = {value}")["v"]
    assert key == "mcp_servers.Roblox_Studio" and parsed["args"] == ROBLOX["args"]
    assert parsed["default_tools_approval_mode"] == "approve"


def test_claude_mcp_only_picked_servers():
    args = claude.Claude(exe="claude.exe").args(Request("p", cwd=".", mcp={"Roblox_Studio": ROBLOX}))
    config = json.loads(args[args.index("--mcp-config") + 1])
    assert list(config["mcpServers"]) == ["Roblox_Studio"] and "--strict-mcp-config" in args
    assert args[args.index("--allowedTools") + 1] == "mcp__Roblox_Studio" and "--disallowedTools" not in args
    plain = claude.Claude(exe="claude.exe").args(Request("p", cwd="."))
    assert plain[plain.index("--disallowedTools") + 1] == "mcp__*" and "--mcp-config" not in plain


def test_mcp_command_routes_servers_to_agents(bus, events, repo, no_user_agent_config):
    write_configs(no_user_agent_config)
    c = Controller(bus, repo, fake_team_factory({"Claude": [], "Codex": [], "Yerel": []}))
    c.submit("/mcp roblox_studio")  # case-insensitive, Codex by default
    assert c.team.mcp_for("Codex") == {"Roblox_Studio": ROBLOX} and c.team.mcp_for("Claude") == {}
    c.submit("/mcp Roblox_Studio ikisi")
    assert c.team.mcp_for("Claude")["Roblox_Studio"]["command"] == "cmd.exe"
    c.store.put("access", "oku")
    assert c.team.mcp_for("Codex") == {}  # read-only access never gets MCP tools
    c.store.put("access", "yaz")
    c.submit("/mcp Roblox_Studio kapa")
    assert c.team.mcp_for("Codex") == {}
    c.submit("/mcp yok")
    assert "MCP sunucusu" in messages(events, "Uyarı")[-1].body
    c.submit("/mcp")
    listing = messages(events, "Sistem")[-1].body
    assert "Roblox_Studio" in listing and "blender" in listing and "sculta" in listing


def test_meter_separates_cached_tokens(repo):
    store = Store(repo)
    store.meter("Codex", {"input_tokens": 188760, "output_tokens": 1079, "cached_tokens": 179968})
    assert store.totals() == (8792, 1079, 179968)
    assert "8,792 yeni giriş (+179,968 önbellek)" in store.stats()
