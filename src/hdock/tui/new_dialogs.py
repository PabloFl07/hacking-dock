"""The dialogs that ask for something new: an image or an engagement."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Input, Label, RadioButton, RadioSet, Static

from hdock.core import images, paths
from hdock.core.images import Image
from hdock.core.metadata import Kind
from hdock.tui.dialogs import ARROWS, LateScreen
from hdock.tui.widgets import built_text


class _ModeBox(Checkbox):
    """Tells the marked ones apart by their shape, not only by their color."""

    @property
    def BUTTON_INNER(self) -> str:  # noqa: N802
        if self.value:
            return "x"
        return " "


class BuildScreen(ModalScreen[list[str] | None]):
    """Asks which modes to build. Returns them, or None if it is cancelled."""

    BINDINGS = [Binding("escape", "dismiss(None)"), *ARROWS]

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


class _Choice(RadioButton):
    """Tells the chosen one apart by its shape, not only by its color."""

    @property
    def BUTTON_INNER(self) -> str:  # noqa: N802
        if self.value:
            return "●"
        return "○"


class _Choices(RadioSet):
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


_KINDS = {
    Kind.LAB: "lab",
    Kind.AUDIT: "audit   [$muted]real client: needs an authorization and a scope[/]",
}


@dataclass(frozen=True)
class New:
    """What was asked for."""

    engagement_id: str
    kind: Kind
    image: Image
    description: str


class NewScreen(LateScreen[New | None]):
    """Asks for a new engagement. Returns it, or None if it is not created.

    `create` receives the dialog and the engagement. It must not block, and ends by calling
    `close_with` or `show_problem`: until then the dialog cannot be closed.
    """

    BINDINGS = [Binding("escape", "cancel"), *ARROWS]

    def __init__(
        self,
        found: list[Image],
        workspaces_dir: str,
        now: datetime,
        create: Callable[["NewScreen", New], None],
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
            with Horizontal(classes="row -tight"):
                yield Label("Description", classes="label")
                yield Input(id="text", select_on_focus=False)
            with Horizontal(classes="row"):
                yield Label("Type", classes="label")
                with _Choices(id="kind"):
                    for kind, label in _KINDS.items():
                        yield _Choice(label, value=kind == Kind.LAB)
            with Horizontal(classes="row"):
                yield Label("Image", classes="label")
                with _Choices(id="image"):
                    for position, image in enumerate(self._images):
                        yield _Choice(self._image_label(image), value=position == 0)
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
        new = New(
            engagement_id,
            list(_KINDS)[self.query_one("#kind", RadioSet).pressed_index],
            self._images[self.query_one("#image", RadioSet).pressed_index],
            self.query_one("#text", Input).value,
        )
        self.query_one("#problem").display = False
        self._set_creating(True)
        self._create(self, new)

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
