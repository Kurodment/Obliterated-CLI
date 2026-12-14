"""Textual interface. Renders bus events; never calls agents directly."""
from __future__ import annotations

import queue
import threading
import time
from pathlib import Path

from rich.console import Group
from rich.markdown import Markdown
from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Input, Label, Static

from .. import VERSION
from ..bus import Bus, Event
from ..controller import COMMANDS, MODES, Controller
from . import theme


class Choice(Static):
    def __init__(self, mode: str, name: str) -> None:
        self.mode = mode
        super().__init__(name, classes="choice", id="mode_" + mode)

    def on_click(self) -> None:
        self.app.controller.select_mode(self.mode)


class Action(Static):
    def __init__(self, command: str, text: str) -> None:
        self.command = command
        super().__init__(text, classes="action")

    def on_click(self) -> None:
        self.app.controller.submit(self.command)


class Message(Static):
    """One feed entry. Streams grow in place."""

    def __init__(self, actor: str, label: str = "", stamp: str = "", body: str = "", kind: str = "message") -> None:
        super().__init__(classes="message " + kind)
        self.actor, self.label, self.kind = actor, label, kind
        self.stamp = stamp or time.strftime("%H:%M")
        self.parts: list[tuple[str, str]] = [("text", body)] if body else []
        self.final: str | None = None
        self.error = False
        self.styles.border_left = ("thick", theme.color(actor))

    def header(self) -> Text:
        title = Text(theme.GLYPH.get(self.actor, "●") + "  " + self.actor, style="bold " + theme.color(self.actor))
        if self.label:
            title.append("   " + self.label, theme.MUTED)
        title.append("    " + self.stamp[:5], theme.DIM)
        return title

    def render_body(self):
        if self.final is not None and not self.error and self.actor in ("Claude", "Codex", "Yerel"):
            tools = Text("".join(f"  ⟡ {t}\n" for k, t in self.parts if k == "tool"), style=theme.DIM)
            return Group(self.header(), tools, Markdown(self.final)) if tools else Group(self.header(), Markdown(self.final))
        body = Text()
        for kind, text in self.parts:
            if kind == "tool":
                if body and not body.plain.endswith("\n"):
                    body.append("\n")
                body.append(f"  ⟡ {text}\n", theme.DIM)
            else:
                body.append(text, theme.ERROR if self.error else theme.TEXT)
        if self.final is None and self.kind == "stream":
            body.append("▌", theme.color(self.actor))
        return Group(self.header(), body)

    def refresh_view(self) -> None:
        self.update(self.render_body())

    def add(self, kind: str, text: str) -> None:
        if kind == "text" and self.parts and self.parts[-1][0] == "text":
            self.parts[-1] = ("text", self.parts[-1][1] + text)
        else:
            self.parts.append((kind, text))


class BoardItem(Static):
    def __init__(self, sender: str, to: str, topic: str, body: str) -> None:
        line = Text()
        line.append(sender, "bold " + theme.color(sender))
        line.append("  →  ", theme.MUTED)
        line.append(to, "bold " + theme.color(to))
        line.append(f"   [{topic}]\n", theme.ACCENT)
        line.append(body, theme.TEXT)
        super().__init__(line, classes="board")


class Obliterated(App):
    TITLE = "Obliterated CLI"
    ENABLE_COMMAND_PALETTE = False
    CSS = theme.CSS
    BINDINGS = [
        Binding("tab", "cycle", priority=True), Binding("f1", "cmd('/yardım')", priority=True),
        Binding("f2", "cmd('/proje')", priority=True), Binding("f3", "cmd('/demo')", priority=True),
        Binding("f4", "cmd('/panel')", priority=True), Binding("f5", "toggle_side", priority=True),
        Binding("ctrl+x", "cmd('/durdur')", priority=True), Binding("ctrl+l", "cmd('/temizle')", priority=True),
        Binding("ctrl+q", "leave", priority=True),
        Binding("pageup", "scroll(-1)", priority=True), Binding("pagedown", "scroll(1)", priority=True),
    ]

    def __init__(self, project: Path, bus: Bus | None = None, controller_factory=Controller) -> None:
        super().__init__()
        self.bus = bus or Bus()
        self.events: queue.SimpleQueue[Event] = queue.SimpleQueue()
        self.bus.subscribe(self.events.put)
        self.project = project
        self.controller_factory = controller_factory
        self.streams: dict[int, Message] = {}
        self.dirty: set[Message] = set()
        self.sent: list[str] = []
        self.cursor = 0
        self.agent_state = {"Claude": "hazır", "Codex": "hazır", "Yerel": "hazır"}
        self.busy = False

    def compose(self) -> ComposeResult:
        with Horizontal(id="top"):
            yield Label("▰╱  OBLITERATED  CLI", id="brand")
            yield Static(id="project", markup=False)
        with Horizontal(id="main"):
            with Vertical(id="center"):
                with Vertical(id="home"):
                    yield Static(theme.logo(), id="logo")
                    yield Static("O B L I T E R A T E D", id="small")
                    yield Static(theme.pair_line(), id="pair")
                    with Horizontal(id="actions"):
                        yield Action("/proje", f"[bold {theme.ACCENT}]F2[/]  Proje seç")
                        yield Action("/demo", f"[bold {theme.ACCENT}]F3[/]  Örnek akış")
                        yield Action("/yardım", f"[bold {theme.ACCENT}]F1[/]  Komutlar")
                yield VerticalScroll(id="feed")
            with Vertical(id="side"):
                yield Static(id="agents")
                yield Static("PANO", id="board_title")
                yield VerticalScroll(id="board")
                yield Static(id="usage")
        with Vertical(id="dock"):
            with Horizontal(id="modes"):
                for mode, name in MODES.items():
                    yield Choice(mode, name)
                yield Static(id="status", markup=False)
            yield Input(id="entry", placeholder="Görevi yaz veya / ile komutları aç…")
            yield Static(id="hint", markup=False)

    def on_mount(self) -> None:
        self.field = self.query_one("#entry", Input)
        self.controller = self.controller_factory(self.bus, self.project)
        self.set_interval(0.05, self.drain)
        self.set_interval(0.25, self.tick)
        self.show_mode(self.controller.mode)
        self.render_side()
        self.field.focus()

    # ------------------------------------------------------------------ events
    def drain(self) -> None:
        handled = 0
        while handled < 400:
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                break
            handled += 1
            self.handle(event)
        for message in self.dirty:
            message.refresh_view()
        if self.dirty:
            self.dirty.clear()
            self.follow()

    def follow(self) -> None:
        feed = self.query_one("#feed", VerticalScroll)
        if feed.max_scroll_y - feed.scroll_y < 6 or self.busy:
            feed.call_after_refresh(feed.scroll_end, animate=False)

    def show_feed(self) -> VerticalScroll:
        self.query_one("#home").display = False
        feed = self.query_one("#feed", VerticalScroll)
        feed.display = True
        return feed

    def handle(self, event: Event) -> None:
        kind = event.kind
        if kind == "message":
            stamp = event.meta.get("time") or time.strftime("%H:%M")
            message = Message(event.actor, event.label, stamp, event.body)
            self.show_feed().mount(message)
            self.dirty.add(message)
        elif kind == "stream.start":
            message = Message(event.actor, event.label, kind="stream")
            self.streams[event.stream] = message
            self.show_feed().mount(message)
            self.dirty.add(message)
        elif kind in ("stream.delta", "stream.tool"):
            message = self.streams.get(event.stream)
            if message:
                message.add("tool" if kind == "stream.tool" else "text", event.body)
                self.dirty.add(message)
        elif kind == "stream.end":
            message = self.streams.pop(event.stream, None)
            if message:
                message.error = bool(event.meta.get("error"))
                if message.error:
                    message.add("text", ("\n" if message.parts else "") + event.body)
                message.final = event.body
                self.dirty.add(message)
        elif kind == "board":
            meta = event.meta
            item = BoardItem(meta.get("sender", event.actor), meta.get("to", ""), meta.get("topic", ""), event.body)
            self.show_feed().mount(item)
            board = self.query_one("#board", VerticalScroll)
            short = event.body if len(event.body) < 220 else event.body[:220] + "…"
            board.mount(BoardItem(meta.get("sender", event.actor), meta.get("to", ""), meta.get("topic", ""), short))
            if len(board.children) > 30:
                board.children[0].remove()
            board.call_after_refresh(board.scroll_end, animate=False)
            self.follow()
        elif kind == "agent":
            self.agent_state[event.actor] = event.body
            self.render_side()
        elif kind == "notify":
            self.notify(event.body)
        elif kind == "ui":
            self.ui_event(event)

    def ui_event(self, event: Event) -> None:
        action = event.body
        if action == "clear":
            self.streams.clear()
            self.query_one("#feed").remove_children()
            self.query_one("#board").remove_children()
            self.query_one("#feed").display = False
            self.query_one("#home").display = True
        elif action == "project":
            self.query_one("#project", Static).update("◆  " + event.meta.get("name", ""))
            self.sent.clear()
            self.cursor = 0
        elif action == "mode":
            self.show_mode(event.meta["mode"])
        elif action == "busy":
            self.busy = event.meta["busy"]
            self.update_hint()
            self.render_side()
        elif action == "exit":
            self.action_leave()
        elif action == "pick":
            threading.Thread(target=self.pick_project, daemon=True).start()

    def pick_project(self) -> None:
        """Folder dialog in its own thread so the TUI keeps drawing."""
        try:
            import tkinter as tk
            from tkinter.filedialog import askdirectory
            root = tk.Tk()
            root.withdraw()
            root.attributes("-topmost", True)
            try:
                path = askdirectory(parent=root, title="Obliterated CLI • Git projesini seç", initialdir=Path.home())
            finally:
                root.destroy()
        except Exception as exc:  # no Tk available: fall back to typing the path
            self.bus.say("Uyarı", f"Klasör penceresi açılamadı ({exc}). /proje C:\\yol yaz.")
            return
        if path:
            self.controller.submit(f'/proje "{path}"')

    # ------------------------------------------------------------------ view
    def show_mode(self, mode: str) -> None:
        for widget in self.query(Choice):
            widget.set_class(widget.mode == mode, "selected")
        local = self.controller.store.get("local") if hasattr(self, "controller") else ""
        self.field.placeholder = {
            "duo": "Görev yaz…  Claude planlar, Codex uygular, birbirlerini inceler.",
            "paralel": "İki ajanın aynı anda incelemesini istediğin konuyu yaz…",
            "claude": "Claude Code'a yaz…", "codex": "Codex'e yaz…",
            "yerel": "Yerel model  " + (local or "/model ile seç"),
        }[mode]
        self.update_hint()

    def update_hint(self) -> None:
        value = self.field.value
        if self.busy:
            hint = f"Ctrl+X  Durdur    /durdur codex  Tek ajan    /kuyruk  {len(self.controller.pending)} sırada    F5  Pano"
        elif value.startswith("/") and " " not in value:
            hint = "   ".join(k for k in COMMANDS if k.startswith(value)) or "F1  Komutlar"
        else:
            hint = "Enter  Gönder    Tab  Mod    /  Komutlar    ↑  Geçmiş    F4  Panel    F5  Pano    Ctrl+Q  Çık"
        self.query_one("#hint", Static).update(hint)

    def render_side(self) -> None:
        text = Text()
        for actor, state in self.agent_state.items():
            active = state not in ("hazır", "hata")
            text.append(("◉ " if active else "○ ") + actor.ljust(8), "bold " + theme.color(actor))
            text.append(state[:22] + "\n", theme.TEXT if active else (theme.ERROR if state == "hata" else theme.DIM))
        self.query_one("#agents", Static).update(text)
        if hasattr(self, "controller"):
            tin, tout = self.controller.store.totals()
            self.query_one("#usage", Static).update(Text(f"Token  {tin:,} ↓  {tout:,} ↑", theme.DIM))

    def tick(self) -> None:
        state = "●  Hazır"
        if self.busy:
            elapsed = int(time.monotonic() - self.controller.started)
            spinner = "◐◓◑◒"[int(time.monotonic() * 4) % 4]
            state = f"{spinner}  {self.controller.phase}  {elapsed // 60:02}:{elapsed % 60:02}"
        self.query_one("#status", Static).update(state)

    def on_resize(self, event) -> None:
        self.screen.set_class(event.size.width < 100, "narrow")
        self.screen.set_class(event.size.height < 24, "short")

    # ------------------------------------------------------------------ input
    def on_input_changed(self) -> None:
        self.update_hint()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        value = event.value.strip()
        if not value:
            return
        self.sent.append(value)
        self.cursor = len(self.sent)
        self.field.value = ""
        self.controller.submit(value)

    def on_key(self, event) -> None:
        if event.key in ("up", "down") and self.sent and self.focused is self.field:
            self.cursor = max(0, min(len(self.sent), self.cursor + (-1 if event.key == "up" else 1)))
            self.field.value = self.sent[self.cursor] if self.cursor < len(self.sent) else ""
            self.field.cursor_position = len(self.field.value)
        elif event.key == "escape":
            self.field.value = ""
            self.field.focus()

    # ------------------------------------------------------------------ actions
    def action_cycle(self) -> None:
        modes = list(MODES)
        self.controller.select_mode(modes[(modes.index(self.controller.mode) + 1) % len(modes)])

    def action_cmd(self, command: str) -> None:
        self.controller.submit(command)

    def action_toggle_side(self) -> None:
        self.screen.toggle_class("noside")

    def action_scroll(self, direction: int) -> None:
        feed = self.query_one("#feed", VerticalScroll)
        feed.scroll_page_down() if direction > 0 else feed.scroll_page_up()

    def action_leave(self) -> None:
        if self.busy:
            self.notify("Görev çalışıyor. Önce Ctrl+X ile durdur.")
        else:
            self.exit()


def launch(project: Path) -> None:
    Obliterated(project).run()


__all__ = ["Obliterated", "launch", "VERSION"]
