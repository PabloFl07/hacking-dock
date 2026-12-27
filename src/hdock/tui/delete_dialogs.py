"""The dialogs that finish with an engagement: what was archived and what will be deleted."""

from dataclasses import dataclass
from enum import Enum

from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, Static

from hdock.core import workspaces
from hdock.core.errors import HdockError, unexpected
from hdock.core.inventory import EngagementStatus, State
from hdock.core.workspaces import Archive, Workspace
from hdock.text import ago, file_size
from hdock.tui.dialogs import ARROWS, LateScreen
from hdock.tui.widgets import is_closing

# In place of what is still being read.
_PENDING = "…"


def _fact(name: str, value: str, value_id: str) -> Horizontal:
    """The values are data: never markup."""
    return Horizontal(
        Label(name, classes="label"),
        Label(value, id=value_id, classes="value", markup=False),
        classes="row -tight",
    )


def _items(title: str, names: tuple[str, ...]) -> ComposeResult:
    if names:
        yield Static(title, classes="-warning")
        yield Static("\n".join(names), markup=False)


class ArchivedScreen(ModalScreen[bool]):
    """Where the zip is and what it lacks. Returns whether to go on to delete the engagement."""

    BINDINGS = [Binding("escape", "dismiss(False)"), *ARROWS]

    def __init__(self, engagement_id: str, archive: Archive, path: str, deletable: bool) -> None:
        super().__init__()
        self._id = engagement_id
        self._archive = archive
        self._path = path
        self._deletable = deletable

    def compose(self) -> ComposeResult:
        with Container(id="archived", classes="dialog") as dialog:
            dialog.border_title = self._id + " archived"
            with Vertical(classes="row"):
                yield _fact("Archive", self._path, "zip")
                yield _fact("SHA-256", self._archive.sha256, "sha256")
            yield Static("The archive is not encrypted.", classes="row -warning")
            if self._archive.skipped or self._archive.renamed:
                # Together, so that the arrows move all of it.
                with VerticalScroll(id="items", classes="row"):
                    yield from _items(
                        "A zip cannot hold these items, so they are not in it:",
                        self._archive.skipped,
                    )
                    yield from _items(
                        "A zip cannot hold these names, so they are written like this:",
                        self._archive.renamed,
                    )
            with Horizontal(classes="buttons"):
                yield Button("Close", id="close")
                if self._deletable:
                    yield Button("Delete the engagement", id="yes", classes="-delete")

    def on_mount(self) -> None:
        self.query_one("#close").focus()

    @on(Button.Pressed)
    def _answered(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "yes")


class DeleteAnswer(Enum):
    DELETE = "delete"
    ARCHIVE = "archive"
    KEEP = "keep"


class DeleteScreen(LateScreen[DeleteAnswer | HdockError]):
    """Shows what would be lost, and only accepts with the exact name.

    It opens before knowing whether it can be deleted, which takes a while: otherwise, what is
    typed meanwhile would reach the main screen, where `x` stops a container.

    Returns the answer or, if it cannot be deleted, the reason.
    """

    @dataclass
    class Checked(Message):
        """Whether it can be deleted. `workspace` is None if there is none left."""

        workspace: Workspace | None
        error: HdockError | None

    BINDINGS = [Binding("escape", "keep"), *ARROWS]

    def __init__(self, status: EngagementStatus, directory: str, archived: bool) -> None:
        super().__init__()
        self._status = status
        self._directory = directory
        self._archived = archived
        self._checked = False

    def compose(self) -> ComposeResult:
        engagement_id = self._status.id
        with Container(id="delete", classes="dialog -danger") as dialog:
            dialog.border_title = "Delete " + engagement_id
            yield Label("[bold]This deletes all its files and cannot be undone.[/]", classes="row")
            with Vertical(classes="row"):
                yield _fact("Created", _PENDING, "age")
                yield _fact("Last change", _PENDING, "idle")
                yield _fact("Contents", _PENDING, "contents")
                yield _fact("Directory", self._directory, "where")
                yield _fact("Container", self._status.state.value, "container")
            yield Static(
                "Anything in the container outside /workspace is lost too.",
                id="outside",
                classes="row -warning",
            )
            yield Static("Type {} to delete it".format(engagement_id), markup=False)
            yield Input(id="name", select_on_focus=False)
            with Horizontal(classes="buttons"):
                yield Button("Delete", id="confirm", classes="-delete", disabled=True)
                yield Button("Archive first", id="archive", classes="-secondary")
                yield Button("Keep it", id="keep")

    def on_mount(self) -> None:
        self._show_state(self._status.state)
        self.query_one("#name").focus()
        self._check()

    @work(thread=True)
    def _check(self) -> None:
        workspace = None
        problem = None
        try:
            workspace = workspaces.check_deletable(self._status.id)
        except HdockError as error:
            problem = error
        except Exception as error:
            problem = unexpected(error)
        self.post_message(self.Checked(workspace, problem))

    @on(Checked)
    def _check_ended(self, event: Checked) -> None:
        # It may have been closed without waiting.
        if is_closing(self) or self not in self.app.screen_stack:
            return
        if event.error is not None:
            self.close_with(event.error)
        elif event.workspace is None:
            self.close_with(HdockError("It no longer has a workspace."))
        else:
            self._show(event.workspace)

    def _show(self, workspace: Workspace) -> None:
        """It can be deleted, and this is what there is."""
        self._checked = True
        contents = "{} files, {}".format(workspace.files, file_size(workspace.size))
        self.query_one("#age", Label).update(ago(workspace.age))
        self.query_one("#idle", Label).update(ago(workspace.idle))
        self.query_one("#contents", Label).update(contents)
        self._show_state(workspace.state)
        self._name_changed()

    def _show_state(self, state: State) -> None:
        has_container = state != State.NO_CONTAINER
        container = self.query_one("#container", Label)
        container.update(state.value)
        container.parent.display = has_container
        self.query_one("#outside").display = has_container
        self.query_one("#archive").display = state != State.RUNNING and not self._archived

    def _matches(self) -> bool:
        return self.query_one("#name", Input).value == self._status.id

    @on(Input.Changed)
    def _name_changed(self) -> None:
        self.query_one("#confirm", Button).disabled = not (self._checked and self._matches())

    @on(Input.Submitted)
    def _submitted(self) -> None:
        # The same as in the CLI: anything but the exact name, Enter included, keeps it.
        if not self._matches():
            self.dismiss(DeleteAnswer.KEEP)
        elif self._checked:
            self.dismiss(DeleteAnswer.DELETE)

    @on(Button.Pressed, "#confirm")
    def _confirmed(self) -> None:
        if self._checked and self._matches():
            self.dismiss(DeleteAnswer.DELETE)

    @on(Button.Pressed, "#archive")
    def _archive_first(self) -> None:
        self.dismiss(DeleteAnswer.ARCHIVE)

    @on(Button.Pressed, "#keep")
    def action_keep(self) -> None:
        self.dismiss(DeleteAnswer.KEEP)
