"""Entry point: `python -m obliterated`, the PyInstaller exe and `obliterated --check`."""
from __future__ import annotations

import sys


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    for stream in (sys.stdout, sys.stderr):  # Windows consoles default to cp1252; we print Turkish
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    # Clodex re-launches `sys.executable -m clodex`; inside the frozen exe that lands here.
    if argv[:2] == ["-m", "clodex"]:
        from . import config
        config.enable_clodex()
        from clodex.cli import main as clodex_main
        return clodex_main(argv[2:])
    from . import VERSION, config
    if argv[:1] in (["--version"], ["-V"]):
        print("Obliterated CLI", VERSION)
        return 0
    if argv[:1] == ["--check"]:
        return check()
    from .controller import initial_project, root_for
    from .ui.app import launch
    config.ensure_data()
    project = root_for(__import__("pathlib").Path(argv[0])) if argv else initial_project()
    if sys.platform == "win32":
        __import__("ctypes").windll.kernel32.SetConsoleTitleW("Obliterated CLI")
    launch(project)
    return 0


def check() -> int:
    from . import VERSION, clodex_mode, config
    from .providers import Claude, Codex, local
    rows = [("Claude Code", Claude().available()), ("Codex", Codex().available()),
            ("Ollama", bool(config.find_ollama())), ("Clodex (isteğe bağlı)", clodex_mode.available())]
    import textual  # noqa: F401
    print("Obliterated CLI", VERSION)
    for name, ok in rows:
        print(f"  {'OK ' if ok else '-- '} {name}")
    print(f"  yerel modeller: {len(local.installed())}")
    return 0 if rows[0][1] or rows[1][1] else 1


if __name__ == "__main__":
    raise SystemExit(main())
