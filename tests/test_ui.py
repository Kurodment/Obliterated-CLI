import asyncio

from conftest import FakeProvider

from obliterated.bus import Bus
from obliterated.controller import Controller
from obliterated.team import Team
from obliterated.ui.app import BoardItem, Message, Obliterated


def factory(bus, project):
    def team(bus, store, project):
        return Team(bus, store, project, {"Claude": FakeProvider("Claude", [lambda r: "**kalın** yanıt"]),
                                          "Codex": FakeProvider("Codex", []), "Yerel": FakeProvider("Yerel", [])})
    return Controller(bus, project, team)


def test_app_renders_commands_streams_and_board(repo):
    async def scenario():
        bus = Bus()
        app = Obliterated(repo, bus, factory)
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            app.controller.submit("/yardım")
            app.controller.submit("/demo")
            await pilot.pause(0.2)
            assert app.query(BoardItem)  # demo posts agent-to-agent messages
            await pilot.press("tab")
            assert app.controller.mode == "paralel"
            app.controller.submit("@claude merhaba")
            for _ in range(50):
                await pilot.pause(0.05)
                if not app.busy and any(m.actor == "Claude" and m.final for m in app.query(Message)):
                    break
            claude = [m for m in app.query(Message) if m.actor == "Claude"]
            assert claude and claude[-1].final == "**kalın** yanıt"
            await pilot.press("f5")
            assert app.screen.has_class("noside")
    asyncio.run(scenario())
