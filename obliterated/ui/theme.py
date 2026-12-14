"""Obliterated look: black, dark red and white."""
from rich.text import Text

BG = "#070707"
PANEL = "#120809"
RED = "#b3122e"
DEEP = "#5c0a16"
ACCENT = "#e0314b"
TEXT = "#eeeeee"
MUTED = "#8c8c8c"
DIM = "#5e5e5e"
ERROR = "#ff3b3b"

AGENTS = {"Claude": "#ff4d5e", "Codex": "#f5f5f5", "Yerel": "#ff8a3d", "Sen": "#a8a8a8",
          "Sistem": MUTED, "Uyarı": ERROR, "Ekip": MUTED}
GLYPH = {"Claude": "◆", "Codex": "■", "Yerel": "▲", "Sen": "›", "Sistem": "·", "Uyarı": "✖"}


def color(actor: str) -> str:
    return AGENTS.get(actor, MUTED)


GLYPHS = {
    "O": "01110 11011 11011 11011 01110", "B": "11110 11001 11110 11001 11110",
    "L": "11000 11000 11000 11000 11111", "I": "1111 0110 0110 0110 1111",
    "T": "111111 001100 001100 001100 001100", "E": "11111 11000 11110 11000 11111",
    "R": "11110 11001 11110 11011 11001", "A": "01110 11011 11111 11011 11011",
    "D": "11110 11011 11011 11011 11110"}


def logo() -> Text:
    text = Text(no_wrap=True)
    for row, shade in enumerate(["#ffffff", "#f0c4c8", "#e0314b", "#b3122e", "#5c0a16"]):
        pixels = "0".join(GLYPHS[c].split()[row] for c in "OBLITERATED")
        text.append(pixels.replace("0", " ").replace("1", "█"), shade)
        if row < 4:
            text.append("\n")
    return text


def pair_line() -> str:
    return (f"[{AGENTS['Claude']}]◆ Claude[/]  planlar    [{AGENTS['Codex']}]■ Codex[/]  uygular    "
            f"[{AGENTS['Yerel']}]▲ Yerel[/]  /model")


CSS = f"""
Screen {{ background: {BG}; color: {TEXT}; }}
#top {{ height: 3; background: {PANEL}; padding: 1 3 0 3; border-bottom: solid {DEEP}; }}
#brand {{ width: 1fr; color: {ACCENT}; text-style: bold; }}
#project {{ width: auto; max-width: 55%; color: {TEXT}; height: 1; }}
#main {{ height: 1fr; }}
#center {{ width: 1fr; }}
#home {{ height: 1fr; align: center middle; }}
#logo {{ width: auto; height: 5; margin-bottom: 1; }}
#small {{ display: none; color: {ACCENT}; text-style: bold; width: auto; }}
#pair {{ width: auto; height: 1; margin-bottom: 1; }}
#actions {{ height: 3; width: auto; align: center middle; }}
.action {{ width: auto; padding: 0 2; color: {MUTED}; }}
.action:hover {{ color: #ffffff; background: {DEEP}; }}
#feed {{ height: 1fr; display: none; padding: 1 2; scrollbar-size: 1 1; scrollbar-color: {DEEP}; }}
.message {{ height: auto; padding: 0 2; margin-bottom: 1; }}
.board {{ height: auto; padding: 0 2; margin: 0 0 1 4; border-left: outer {DEEP}; background: {PANEL}; }}
#side {{ width: 38; background: {PANEL}; border-left: solid {DEEP}; padding: 1 1; }}
#agents {{ height: auto; margin-bottom: 1; }}
#board_title {{ color: {ACCENT}; text-style: bold; height: 1; }}
#board {{ height: 1fr; scrollbar-size: 1 1; }}
#board .board {{ margin: 0 0 1 0; padding: 0 1; }}
#usage {{ height: 1; }}
#dock {{ height: auto; padding: 0 3; border-top: solid {DEEP}; }}
#modes {{ height: 1; margin: 1 0; }}
.choice {{ width: auto; padding: 0 2; height: 1; color: {MUTED}; }}
.choice:hover {{ background: {DEEP}; color: #ffffff; }}
.selected {{ color: #ffffff; background: {RED}; text-style: bold; }}
#status {{ width: 1fr; text-align: right; color: {ACCENT}; height: 1; }}
#entry {{ height: 3; border: round {DEEP}; background: {PANEL}; padding: 0 1; }}
#entry:focus {{ border: round {ACCENT}; }}
#entry > .input--placeholder {{ color: {DIM}; }}
#hint {{ height: 1; margin: 0 0 1 1; color: {DIM}; }}
Screen.noside #side {{ display: none; }}
Screen.narrow #side {{ display: none; }}
Screen.narrow #logo {{ display: none; }}
Screen.narrow #small {{ display: block; }}
Screen.narrow .choice, Screen.narrow .action {{ padding: 0 1; }}
Screen.narrow #dock, Screen.narrow #feed {{ padding: 0 1; }}
Screen.short #top {{ height: 1; padding: 0 1; }}
Screen.short #actions {{ height: 1; }}
Screen.short #hint {{ margin: 0; }}
Screen.short #logo {{ display: none; }}
Screen.short #small {{ display: block; }}
"""
