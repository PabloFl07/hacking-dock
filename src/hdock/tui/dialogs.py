"""Dialogs, on top of the main screen."""

from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Static


class ErrorScreen(ModalScreen[None]):
    """The whole message of an error. Its text can be selected, to copy the commands in it."""

    BINDINGS = [Binding("escape", "dismiss(None)")]

    def __init__(self, message: str) -> None:
        super().__init__()
        self._message = message

    def compose(self) -> ComposeResult:
        with Container(id="error", classes="dialog -danger") as dialog:
            dialog.border_title = "Error"
            with VerticalScroll(classes="row", can_focus=False):
                yield Static(self._message, id="message", markup=False)
            with Horizontal(classes="buttons"):
                yield Button("Close", id="close")

    @on(Button.Pressed, "#close")
    def _close(self) -> None:
        self.dismiss(None)
