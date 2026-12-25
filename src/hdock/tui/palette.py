"""What Textual's command palette offers: only hdock's actions."""

from collections.abc import Callable
from functools import partial

from textual.command import DiscoveryHit, Hit, Hits, Provider
from textual.content import Content
from textual.markup import escape


class Commands(Provider):
    """The commands of the main screen, as they were when the palette was opened."""

    async def startup(self) -> None:
        self._commands: list[tuple[str, Callable]] = [
            (command.text, partial(self.screen.run_command, command))
            for command in self.screen.commands()
        ]

    async def discover(self) -> Hits:
        for text, run in self._commands:
            yield DiscoveryHit(Content(text), run, text)

    async def search(self, query: str) -> Hits:
        matcher = self.matcher(query)
        for text, run in self._commands:
            score = matcher.match(text)
            if score > 0:
                yield Hit(score, matcher.highlight(escape(text)), run, text)
