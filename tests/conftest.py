import os
import subprocess
import tempfile
from pathlib import Path

import pytest

# Isolate app data before any obliterated module is imported.
_DATA = Path(tempfile.mkdtemp(prefix="obliterated-test-"))
os.environ["OBLITERATED_DATA"] = str(_DATA)
os.environ["OBLITERATED_DEMO"] = str(_DATA / "Demo")

from obliterated.bus import Bus  # noqa: E402
from obliterated.providers import ProviderError, Reply  # noqa: E402


def git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q")
    (tmp_path / "app.py").write_text("print('hi')\n", encoding="utf-8")
    git(tmp_path, "add", "-A")
    git(tmp_path, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
    return tmp_path


class FakeProvider:
    """Scripted provider: `script` is a list of callables(request) -> text, consumed in order."""

    def __init__(self, name, script):
        self.name = name
        self.script = list(script)
        self.requests = []
        self.ctx = 8192

    def available(self):
        return True

    def run(self, request, stream, jobs):
        self.requests.append(request)
        if not self.script:
            raise ProviderError(f"{self.name}: beklenmeyen çağrı")
        text = self.script.pop(0)(request)
        stream.delta(text)
        return Reply(text, {"input_tokens": 10, "output_tokens": 5})


@pytest.fixture
def bus():
    return Bus()


@pytest.fixture
def events(bus):
    seen = []
    bus.subscribe(seen.append)
    return seen


@pytest.fixture(autouse=True)
def no_user_agent_config(monkeypatch, tmp_path_factory):
    """Tests never read the real ~/.claude.json or ~/.codex/config.toml."""
    from obliterated import mcp
    empty = tmp_path_factory.mktemp("agent-config")
    monkeypatch.setattr(mcp, "CLAUDE_FILE", empty / "claude.json")
    monkeypatch.setattr(mcp, "CODEX_FILE", empty / "config.toml")
    return empty
