"""The Textual application and its theme."""

from typing import Any

from textual.app import App
from textual.theme import Theme

from hdock.constants import APP_NAME
from hdock.tui.main_screen import MainScreen

THEME = Theme(
    name=APP_NAME,
    dark=True,
    primary="#83a598",
    accent="#fabd2f",
    background="#282828",
    surface="#3c3836",
    panel="#3c3836",
    foreground="#fbf1c7",
    success="#b8bb26",
    warning="#fe8019",
    error="#fb4934",
    variables={
        "muted": "#bdae93",
        "dim": "#a89984",
        "line": "#665c54",
        "selection": "#83a598",
        "on-selection": "#1d2021",
        "surface-high": "#504945",
        "dialog": "#32302f",
        "scrim": "#1d2021",
    },
)


class HdockApp(App[None]):
    CSS_PATH = "hdock.tcss"
    TITLE = APP_NAME
    # Textual's palette only has its own commands, not hdock's.
    ENABLE_COMMAND_PALETTE = False

    def __init__(self) -> None:
        super().__init__()
        self._main = MainScreen()

    def get_theme_variable_defaults(self) -> dict[str, str]:
        """So that the styles also load with Textual's other themes."""
        return dict(THEME.variables)

    def on_mount(self) -> None:
        self.register_theme(THEME)
        self.theme = THEME.name
        self.push_screen(self._main)

    async def run_async(self, **options: Any) -> None:
        """On closing, waits for the actions under way: by then the terminal is back to normal.

        Raises `HdockError` if any of them fails, because there is no longer a dialog to show it.
        """
        await super().run_async(**options)
        await self._main.finish_actions()
