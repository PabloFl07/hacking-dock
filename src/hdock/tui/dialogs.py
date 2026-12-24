"""Dialogs, on top of the main screen."""

from collections.abc import Callable
from datetime import datetime

from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Input, Label, RadioButton, RadioSet, Static

from hdock.core import images, paths
from hdock.core.images import Image
from hdock.tui.widgets import built_text

# The text fields and the image list use some of them themselves.
_ARROWS = (
    Binding("up,left", "app.focus_previous"),
    Binding("down,right", "app.focus_next"),
)


class _MessageScreen(ModalScreen[None]):
    """A text and a button to close it. The text can be selected, to copy the commands in it."""

    BINDINGS = [Binding("escape", "dismiss(None)")]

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

    BINDINGS = [Binding("escape", "dismiss(False)"), *_ARROWS]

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


class _ModeBox(Checkbox):
    """Tells the marked ones apart by their shape, not only by their color."""

    @property
    def BUTTON_INNER(self) -> str:  # noqa: N802
        if self.value:
            return "x"
        return " "


class BuildScreen(ModalScreen[list[str] | None]):
    """Asks which modes to build. Returns them, or None if it is cancelled."""

    BINDINGS = [Binding("escape", "dismiss(None)"), *_ARROWS]

    def __init__(self, modes: list[str]) -> None:
        super().__init__()
        self._modes = modes

    def compose(self) -> ComposeResult:
        only_one = len(self._modes) == 1
        with Container(id="new-build", classes="dialog") as dialog:
            dialog.border_title = "Build an image"
            with Horizontal(classes="row"):
                yield Label("Modes", classes="label")
                with VerticalScroll(id="modes", can_focus=False):
                    for mode in self._modes:
                        yield _ModeBox(mode, value=only_one)
            yield Static(
                "Downloads today's versions. It needs network access and takes a few minutes.",
                classes="row",
            )
            with Horizontal(classes="buttons"):
                yield Button("Build", id="start", classes="-primary", disabled=not only_one)
                yield Button("Cancel", id="cancel")

    def on_mount(self) -> None:
        # With nothing to choose, Enter builds.
        if len(self._modes) == 1:
            self.query_one("#start").focus()

    def _marked(self) -> list[str]:
        boxes = self.query(_ModeBox)
        return [mode for mode, box in zip(self._modes, boxes, strict=True) if box.value]

    @on(Checkbox.Changed)
    def _modes_changed(self) -> None:
        self.query_one("#start", Button).disabled = not self._marked()

    @on(Button.Pressed, "#start")
    def _start(self) -> None:
        self.dismiss(self._marked())

    @on(Button.Pressed, "#cancel")
    def _cancel(self) -> None:
        self.dismiss(None)


class _ImageButton(RadioButton):
    """Tells the chosen one apart by its shape, not only by its color."""

    @property
    def BUTTON_INNER(self) -> str:  # noqa: N802
        if self.value:
            return "●"
        return "○"


class _ImageList(RadioSet):
    """The arrows leave the list at its ends. Textual would go round it, with no way out."""

    BINDINGS = [Binding("up", "up"), Binding("down", "down")]

    def action_up(self) -> None:
        if self.children[0].has_class("-selected"):
            self.screen.focus_previous()
        else:
            self.action_previous_button()

    def action_down(self) -> None:
        if self.children[-1].has_class("-selected"):
            self.screen.focus_next()
        else:
            self.action_next_button()


class NewScreen(ModalScreen[str | None]):
    """Asks for a new engagement. Returns its ID, or None if it is not created.

    `create` receives the dialog, the ID, the image and the description. It must not block, and
    ends by calling `dismiss` or `show_problem`: until then the dialog cannot be closed.
    """

    BINDINGS = [Binding("escape", "cancel"), *_ARROWS]

    def __init__(
        self,
        found: list[Image],
        workspaces_dir: str,
        now: datetime,
        create: Callable[["NewScreen", str, Image, str], None],
    ) -> None:
        super().__init__()
        self._images = found
        self._workspaces_dir = workspaces_dir
        self._now = now
        self._create = create
        self._creating = False

    def compose(self) -> ComposeResult:
        with Container(id="new", classes="dialog") as dialog:
            dialog.border_title = "New engagement"
            with Horizontal(classes="row -tight"):
                yield Label("ID", classes="label")
                # Selected on focus, the next key would delete it all after an error.
                yield Input(id="id", select_on_focus=False)
            yield Label("3 to 40: a-z, 0-9 and hyphens", id="rule", classes="help")
            with Horizontal(classes="row"):
                yield Label("Description", classes="label")
                yield Input(id="text", select_on_focus=False)
            with Horizontal(classes="row"):
                yield Label("Image", classes="label")
                with _ImageList():
                    for position, image in enumerate(self._images):
                        yield _ImageButton(self._image_label(image), value=position == 0)
            with Horizontal(classes="row"):
                yield Label("Workspace", classes="label")
                yield Label("", id="path", markup=False)
            with VerticalScroll(id="problem", classes="row", can_focus=False):
                yield Static(id="problem-text", markup=False)
            with Horizontal(classes="buttons"):
                yield Button("Create", id="create", classes="-primary", disabled=True)
                yield Button("Cancel", id="cancel")

    def on_mount(self) -> None:
        self.query_one("#problem").display = False
        self._validate()

    def show_problem(self, message: str) -> None:
        """It could not be created. What was typed stays, to correct it and try again."""
        self._set_creating(False)
        self.query_one("#problem-text", Static).update(message)
        self.query_one("#problem").display = True
        self.query_one("#id", Input).focus()

    def _image_label(self, image: Image) -> str:
        built = built_text(image, self._now)
        style = "$muted"
        if images.is_outdated(image):
            built += ", rebuild it"
            style = "$warning"
        width = max(len(other.tag) for other in self._images) + 3
        return "{}[{}]{}[/]".format(image.tag.ljust(width), style, built)

    @on(Input.Changed, "#id")
    def _id_changed(self) -> None:
        self.query_one("#problem").display = False
        self._validate()

    def _validate(self) -> None:
        value = self.query_one("#id", Input).value
        valid = paths.is_valid_engagement_id(value)
        self.query_one("#rule").set_class(bool(value) and not valid, "-invalid")
        self.query_one("#create", Button).disabled = self._creating or not valid
        self.query_one("#path", Label).update("{}/{}".format(self._workspaces_dir, value))

    @on(Input.Submitted)
    @on(Button.Pressed, "#create")
    def _submit(self) -> None:
        engagement_id = self.query_one("#id", Input).value
        if self._creating or not paths.is_valid_engagement_id(engagement_id):
            return
        image = self._images[self.query_one(RadioSet).pressed_index]
        self.query_one("#problem").display = False
        self._set_creating(True)
        self._create(self, engagement_id, image, self.query_one("#text", Input).value)

    def _set_creating(self, creating: bool) -> None:
        self._creating = creating
        label = "Create"
        if creating:
            label = "Creating…"
        button = self.query_one("#create", Button)
        button.label = label
        # Textual does not adjust the width on its own, and the text would be cut.
        button.refresh(layout=True)
        for widget in self.query("Input, RadioSet, #cancel"):
            widget.disabled = creating
        self._validate()

    @on(Button.Pressed, "#cancel")
    def action_cancel(self) -> None:
        if not self._creating:
            self.dismiss(None)
