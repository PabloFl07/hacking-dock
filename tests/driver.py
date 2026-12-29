"""Runs the TUI without a terminal, and looks at it as the user does."""

import asyncio

from textual.widgets import DataTable

from hdock.tui.app import HdockApp

WIDE = (120, 34)
NARROW = (80, 24)


class Terminal:
    """The running TUI, as the user sees it."""

    def __init__(self, app, pilot):
        self.app = app
        self.pilot = pilot

    async def settle(self):
        # Reading the data may start a measurement.
        for _ in range(2):
            await self.until(lambda: not self.main._actions.untold)
            await self.app.workers.wait_for_complete()
            await self.pilot.pause()

    async def press(self, *keys):
        await self.pilot.press(*keys)
        await self.settle()

    async def type(self, text):
        """At once: long texts take several seconds key by key."""
        self.app.focused.insert_text_at_cursor(text)
        await self.settle()

    async def until(self, condition):
        """Waits without `settle`, for when there is a thread that does not end yet."""
        async with asyncio.timeout(10):
            while not condition():
                await self.pilot.pause(0.01)

    async def shows(self, text):
        await self.until(lambda: text in self.text)

    async def refresh(self):
        self.main.reload()
        await self.settle()

    @property
    def main(self):
        return self.app.screen_stack[1]

    @property
    def selected(self):
        return self.main.query_one("#engagements", DataTable).selected

    @property
    def text(self):
        strips = self.app.screen._compositor.render_strips()
        return "\n".join("".join(segment.text for segment in strip) for strip in strips)


def use(scenario, size=WIDE):
    """Opens the TUI, runs the scenario and returns the application, already closed."""

    async def run():
        app = HdockApp()
        async with app.run_test(size=size, notifications=True) as pilot:
            terminal = Terminal(app, pilot)
            await terminal.settle()
            await scenario(terminal)
        return app

    return asyncio.run(run())
