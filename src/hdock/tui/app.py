"""The Textual application and its theme."""

from typing import Any

from textual.app import App
from textual.binding import Binding
from textual.theme import Theme

from hdock.constants import APP_NAME
from hdock.tui.dialogs import ConfirmScreen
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
    # Without Textual's own commands. hdock's are in the main screen.
    COMMANDS = set()
    # In place of Textual's `^p`. Without priority: in a text field it is a letter.
    BINDINGS = [Binding("P", "command_palette", show=False)]

    def __init__(self) -> None:
        super().__init__()
        self._main = MainScreen()
        # Whether the question about quitting is open.
        self._asking = False

    def get_theme_variable_defaults(self) -> dict[str, str]:
        """So that the styles also load with Textual's other themes."""
        return dict(THEME.variables)

    def on_mount(self) -> None:
        self.register_theme(THEME)
        self.theme = THEME.name
        self.push_screen(self._main)

    def action_command_palette(self) -> None:
        """Not over a dialog: its commands belong to the main screen."""
        if self.screen is self._main:
            super().action_command_palette()

    async def action_quit(self) -> None:
        """Replaces Textual's, for `q` and `^q`: a build under way is lost by quitting."""
        if self._asking:
            return
        if not self._main.is_building():
            self.exit()
            return

        def answered(quit_now: bool | None) -> None:
            self._asking = False
            if quit_now:
                self.exit()

        self._asking = True
        message = "A build is running. Quitting cancels it."
        self.push_screen(
            ConfirmScreen("Quit", message, "Quit", "Keep building", danger=True), answered
        )

    async def run_async(self, **options: Any) -> None:
        """On closing, waits for what is under way: by then the terminal is back to normal.

        Raises `HdockError` if any action fails, because there is no longer a dialog to show it.
        """
        try:
            await super().run_async(**options)
        finally:
            # However it ends: the command does not finish while the build goes on.
            self._main.stop_build()
        await self._main.finish()
