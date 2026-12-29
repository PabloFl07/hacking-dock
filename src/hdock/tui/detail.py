"""What is known about the selected engagement, and what can be done in each state."""

from dataclasses import dataclass

from textual import on, work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.content import Content
from textual.message import Message
from textual.widgets import Label, Static

from hdock.core import readiness, workspaces
from hdock.core.errors import HdockError
from hdock.core.inventory import EngagementStatus, State
from hdock.core.metadata import Kind
from hdock.core.workspaces import Workspace
from hdock.text import ago, file_size, kind_text, modes_text, not_ready_text
from hdock.tui.palette import Command
from hdock.tui.widgets import (
    BUSY_STYLE,
    STATE_STYLES,
    UNKNOWN,
    KeyHint,
    created_text,
    is_closing,
)

_ON_STOPPED = (
    ("Enter", "Start and open a shell", "shell"),
    ("s", "Start only", "start"),
    ("e", "Edit its details", "details"),
    ("p", "See its scope", "scope"),
    ("t", "See its files", "files"),
    ("o", "Open its folder", "open_folder"),
    ("a", "Archive to a zip", "archive"),
    ("d", "Delete", "delete"),
)
# What can be done in each state: key, text and action. Enter comes first if it applies.
ACTIONS = {
    State.RUNNING: (
        ("Enter", "Open a shell", "shell"),
        ("x", "Stop, closing its shells", "stop"),
        ("e", "Edit its details", "details"),
        ("p", "See its scope", "scope"),
        ("t", "See its files", "files"),
        ("o", "Open its folder", "open_folder"),
        ("d", "Delete", "delete"),
    ),
    State.STOPPED: _ON_STOPPED,
    State.NO_CONTAINER: _ON_STOPPED,
    State.NO_WORKSPACE: (("d", "Delete", "delete"),),
}

_MEASURING = "…"
_NO_CONTAINER = (
    "It has no container, but its files are kept. "
    "Starting it creates a new one with the same image."
)


@dataclass(frozen=True)
class Row:
    """An engagement of the list, with its directory as it is shown.

    `stamp` changes when its details or its scope do, to check again whether it can be started.
    """

    status: EngagementStatus
    directory: str
    stamp: tuple[object, ...] = ()


def only_container(status: EngagementStatus) -> bool:
    """Whether only its container can be deleted: the directory is missing or is not its own."""
    return status.state == State.NO_WORKSPACE or status.foreign or status.mismatched


def has_spare_container(status: EngagementStatus) -> bool:
    """Whether its container can be deleted apart from its data, which `Delete` does not do."""
    return status.state in (State.RUNNING, State.STOPPED) and not only_container(status)


def actions_for(status: EngagementStatus) -> tuple[tuple[str, str, str], ...]:
    found = []
    for key, label, action in ACTIONS[status.state]:
        if only_container(status):
            # The files in the directory are not the ones the container was created with.
            if action in ("details", "scope"):
                continue
            if action == "delete":
                label = "Delete the container"
        found.append((key, label, action))
    return tuple(found)


def commands_for(status: EngagementStatus) -> list[Command]:
    """The same for the palette, which also has room for deleting only the container."""
    options = [(label, action) for _, label, action in actions_for(status)]
    if has_spare_container(status):
        options.append(("Delete only the container", "delete_container"))
    return [
        Command("{}: {}".format(status.id, label), action, status.id) for label, action in options
    ]


def _what_is_left(status: EngagementStatus) -> str | None:
    """What is missing or wrong in its files. None if nothing, or if it does not matter."""
    if only_container(status):
        return None
    try:
        return not_ready_text(readiness.validate(status.id))
    except (HdockError, OSError):
        # It may have been deleted in the meantime: the next refresh will tell.
        return None


class Fact(Horizontal):
    def __init__(self, name: str, classes: str = "", **options: str) -> None:
        super().__init__(classes="fact " + classes, **options)
        self._name_text = name

    def compose(self) -> ComposeResult:
        yield Label(self._name_text, classes="name")
        # Data is never markup: `engagement.yaml` can be edited from inside the container.
        yield Label("", classes="value", markup=False)

    def change(self, value: str | Content) -> None:
        self.query_one(".value", Label).update(value)


class Detail(VerticalScroll, can_focus=False):
    """What is known about the selected engagement and what can be done with it.

    Its widgets are always the same and only their texts change: replacing them would fail if the
    TUI is closed halfway.
    """

    @dataclass
    class Measured(Message):
        """`workspace` is None if it could not be measured."""

        row: Row
        workspace: Workspace | None

    @dataclass
    class Checked(Message):
        """`not_ready` is what is left to do before starting it, None if nothing."""

        row: Row
        not_ready: str | None

    def __init__(self) -> None:
        super().__init__(id="detail", classes="panel")
        # What it shows: the engagement and the action under way.
        self._row: Row | None = None
        self._busy: str | None = None

    def compose(self) -> ComposeResult:
        with Vertical(id="facts"):
            yield Static(id="description", markup=False)
            yield Fact("State", "-wide-only", id="state")
            yield Static(id="not-ready", markup=False)
            yield Fact("Type", "-wide-only", id="kind")
            yield Fact("Client", id="client")
            yield Fact("Image", id="image")
            yield Fact("Modes", "-wide-only", id="modes")
            yield Fact("Created", id="created")
            yield Fact("Changed", "-wide-only", id="changed")
            yield Fact("Files", "-wide-only", id="files")
            with Vertical(id="workspace"):
                yield Label("Workspace", classes="name")
                yield Label("", id="directory", markup=False)
            # In a box, because the warning's own `display` would win over `-wide-only`.
            with Vertical(classes="-wide-only", id="warning-box"):
                yield Static(id="warning", markup=False)
        with Vertical(id="actions"):
            for _ in range(max(len(actions) for actions in ACTIONS.values())):
                yield KeyHint(width=6)

    def on_mount(self) -> None:
        self._show_parts(False)

    def show(self, row: Row | None, busy: str | None) -> None:
        """`busy` is the action under way, if any.

        Without changes it does nothing: measuring goes through all the files.
        """
        if row is None:
            # Even if there was none: after `forget`, the old one is still on the screen.
            self._row = None
            self._busy = None
            self.border_title = ""
            self._show_parts(False)
            return
        same_row = row == self._row
        if same_row and busy == self._busy:
            return
        # Of the one that is on the screen, what was known stays until it is checked again.
        if self.border_title != row.status.id:
            self._show_readiness(None)
        self._row = row
        self._busy = busy
        if not same_row:
            self._show_facts(row.status, row.directory)
            if row.status.state != State.NO_WORKSPACE:
                self._measure(row)
        self._show_state(row.status, busy)

    def forget(self) -> None:
        """The next time everything is shown and measured again, even if it is the same."""
        self._row = None

    def _show_facts(self, status: EngagementStatus, directory: str) -> None:
        """Changed and Files stay pending until it is measured, if there is something to measure.

        The state and the actions are left to `_show_state`, because they can change on their own.
        """
        self.border_title = status.id
        description = ""
        image = UNKNOWN
        client = None
        if status.engagement is not None:
            description = status.engagement.description
            image = status.engagement.image_tag
            if status.engagement.kind == Kind.AUDIT:
                client = status.engagement.client or UNKNOWN
        usage = _MEASURING
        if status.state == State.NO_WORKSPACE:
            usage = UNKNOWN
        warning = status.warning
        if warning is None and status.state == State.NO_CONTAINER:
            warning = _NO_CONTAINER
        self.query_one("#description", Static).update(description)
        self._change("#kind", kind_text(status))
        self._change("#client", client or "")
        self.query_one("#client").display = client is not None
        self._change("#image", image)
        self._change("#modes", modes_text(status.modes))
        self._change("#created", created_text(status))
        self._change("#changed", usage)
        self._change("#files", usage)
        self.query_one("#directory", Label).update(directory)
        self.query_one("#warning", Static).update(warning or "")
        self.query_one("#warning", Static).display = warning is not None
        self._show_parts(True)
        self.scroll_home(animate=False)

    def _show_state(self, status: EngagementStatus, busy: str | None) -> None:
        """Until the action under way ends, there are no others."""
        state = status.state
        style = STATE_STYLES[state]
        text = state.value
        actions = actions_for(status)
        if busy is not None:
            style = BUSY_STYLE
            text = busy
            actions = ()
        elif state == State.STOPPED:
            # The muted color is for the names here, so the value needs to stand out.
            style = "bold"
        self._change("#state", Content.from_markup("[{}]{}[/]".format(style, text)))
        for position, hint in enumerate(self.query(KeyHint)):
            hint.display = position < len(actions)
            if hint.display:
                hint.change(*actions[position])

    def _show_readiness(self, not_ready: str | None) -> None:
        text = self.query_one("#not-ready", Static)
        text.display = not_ready is not None
        if not_ready is not None:
            text.update("Not ready: " + not_ready)

    @work(thread=True)
    def _measure(self, row: Row) -> None:
        """First whether it can be started: going through all its files may take longer."""
        self.post_message(self.Checked(row, _what_is_left(row.status)))
        try:
            workspace = workspaces.describe(row.status)
        except (HdockError, OSError):
            # It may have been deleted in the meantime: the next refresh will tell.
            workspace = None
        self.post_message(self.Measured(row, workspace))

    @on(Checked)
    def _checked(self, event: Checked) -> None:
        if not is_closing(self) and event.row == self._row:
            self._show_readiness(event.not_ready)

    @on(Measured)
    def _measured(self, event: Measured) -> None:
        # By now another one may be selected.
        if is_closing(self) or event.row != self._row:
            return
        changed = UNKNOWN
        files = UNKNOWN
        if event.workspace is not None:
            changed = ago(event.workspace.idle)
            files = "{}, {}".format(event.workspace.files, file_size(event.workspace.size))
        self._change("#changed", changed)
        self._change("#files", files)

    def _change(self, selector: str, value: str | Content) -> None:
        self.query_one(selector, Fact).change(value)

    def _show_parts(self, visible: bool) -> None:
        for part in ("#facts", "#actions"):
            self.query_one(part, Vertical).display = visible
