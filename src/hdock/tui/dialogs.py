"""The dialogs that anything can use, on top of the main screen: a message or a question."""

from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Static

# The text fields and the image list use some of them themselves.
ARROWS = (
    Binding("up,left", "app.focus_previous"),
    Binding("down,right", "app.focus_next"),
)


class LateScreen[Result](ModalScreen[Result]):
    """A dialog that something else can close, such as the end of an action."""

    def __init__(self) -> None:
        super().__init__()
        self._late_results: list[Result] = []

    def close_with(self, result: Result) -> None:
        """Like `dismiss`, which closes the dialog on top, even if it is not this one."""
        if self.is_active:
            self.dismiss(result)
        else:
            self._late_results.append(result)

    @on(events.ScreenResume)
    def _uncovered(self) -> None:
        if self._late_results:
            self.dismiss(self._late_results.pop())


class _MessageScreen(ModalScreen[None]):
    """A text and a button to close it. The text can be selected, to copy the commands in it."""

    BINDINGS = [
        Binding("escape", "dismiss(None)"),
        Binding("up", "scroll(-1)"),
        Binding("down", "scroll(1)"),
    ]

    def __init__(self, title: str, message: str, classes: str = "") -> None:
        super().__init__()
        self._texts = (title, message)
        self._dialog_classes = classes

    def compose(self) -> ComposeResult:
        title, message = self._texts
        with Container(classes="dialog -message " + self._dialog_classes) as dialog:
            dialog.border_title = title
            with VerticalScroll(classes="row", can_focus=False):
                yield Static(message, id="message", markup=False)
            with Horizontal(classes="buttons"):
                yield Button("Close", id="close")

    def action_scroll(self, lines: int) -> None:
        """The button has the focus, so the text does not get the keys."""
        self.query_one(VerticalScroll).scroll_relative(y=lines, animate=False)

    @on(Button.Pressed, "#close")
    def _close(self) -> None:
        self.dismiss(None)


class ErrorScreen(_MessageScreen):
    """The whole message of an error."""

    def __init__(self, message: str) -> None:
        super().__init__("Error", message, "-danger")


class NoticeScreen(_MessageScreen):
    """Why something cannot be done now."""


class ConfirmScreen(ModalScreen[bool]):
    """A question with two buttons. Returns whether the first one was chosen.

    With `danger`, something is lost by accepting: Enter on opening it does not accept.
    """

    BINDINGS = [Binding("escape", "dismiss(False)"), *ARROWS]

    def __init__(self, title: str, message: str, yes: str, no: str, danger: bool = False) -> None:
        super().__init__()
        self._texts = (title, message, yes, no)
        self._danger = danger

    def compose(self) -> ComposeResult:
        title, message, yes, no = self._texts
        border = ""
        style = "-primary"
        if self._danger:
            border = "-danger"
            style = "-delete"
        with Container(classes="dialog -confirm " + border) as dialog:
            dialog.border_title = title
            yield Static(message, classes="row", markup=False)
            with Horizontal(classes="buttons"):
                yield Button(yes, id="yes", classes=style)
                yield Button(no, id="no")

    def on_mount(self) -> None:
        if self._danger:
            self.query_one("#no").focus()

    @on(Button.Pressed)
    def _answered(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "yes")
