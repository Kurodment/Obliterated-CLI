"""Start the Clodex tools with the standalone Codex CLI on Windows."""
import os
from pathlib import Path

from clodex.cli import main

install = Path(__file__).resolve().parent
codex_bin = install / "codex-cli/node_modules/@openai/codex-win32-x64/vendor/x86_64-pc-windows-msvc/bin"
claude_bin = Path.home() / ".local/bin"
os.environ["PATH"] = os.pathsep.join((str(codex_bin), str(claude_bin), os.environ.get("PATH", "")))
for name in (
    "CODEX_APP_RUNTIME_CLI_PATH",
    "CODEX_CLI_PATH",
    "CODEX_WINDOWS_REGISTERED_CORE",
    "CODEX_WINDOWS_SANDBOX_PACKAGE_FAMILY",
    "CODEX_APP_TOOLS_PIPE_PATH",
    "CODEX_TASK_WORKSPACE_VERIFYING_IDENTITY",
    "CLAUDECODE",
):
    os.environ.pop(name, None)

raise SystemExit(main())
