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


class MessageScreen(ModalScreen[str | None]):
    """A text and what can be done about it. The text can be selected, to copy the commands in it.

    `choices` are the names of the buttons, by what is returned with each one. Closing it returns
    None.
    """

    BINDINGS = [
        Binding("escape", "dismiss(None)"),
        Binding("up", "scroll(-1)"),
        Binding("down", "scroll(1)"),
        Binding("left", "app.focus_previous"),
        Binding("right", "app.focus_next"),
    ]

    def __init__(
        self,
        title: str,
        message: str,
        classes: str = "",
        choices: dict[str, str] | None = None,
        close: str = "Close",
    ) -> None:
        super().__init__()
        self._texts = (title, message)
        self._dialog_classes = classes
        self._choices = choices or {}
        self._close_label = close

    def compose(self) -> ComposeResult:
        title, message = self._texts
        with Container(classes="dialog -message " + self._dialog_classes) as dialog:
            dialog.border_title = title
            with VerticalScroll(classes="row", can_focus=False):
                yield Static(message, id="message", markup=False)
            with Horizontal(classes="buttons"):
                for choice, label in self._choices.items():
                    yield Button(label, id=choice, classes="-primary")
                yield Button(self._close_label, id="close")

    def action_scroll(self, lines: int) -> None:
        """The buttons have the focus, so the text does not get the keys."""
        self.query_one(VerticalScroll).scroll_relative(y=lines, animate=False)

    @on(Button.Pressed)
    def _chosen(self, event: Button.Pressed) -> None:
        if event.button.id in self._choices:
            self.dismiss(event.button.id)
        else:
            self.dismiss(None)


class ErrorScreen(MessageScreen):
    """The whole message of an error."""

    def __init__(self, message: str) -> None:
        super().__init__("Error", message, "-danger")


class NoticeScreen(MessageScreen):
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
