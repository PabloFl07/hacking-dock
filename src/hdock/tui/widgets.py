"""The pieces of the main screen: tables, detail and key hints."""

from datetime import datetime

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.content import Content
from textual.widgets import DataTable, Input, Label, Static

from hdock.core.engagements import EngagementStatus, State
from hdock.core.images import Image
from hdock.core.workspaces import Workspace
from hdock.text import DATE_FORMAT, ago, file_size

UNKNOWN = "unknown"

# Color and weight of each state. Always next to its name: the color is never the only clue.
STATE_STYLES = {
    State.RUNNING: "bold $success",
    State.STOPPED: "$muted",
    State.NO_CONTAINER: "$warning",
    State.NO_WORKSPACE: "$error",
}

# What can be done in each state: key, text and action. Enter comes first if it applies.
ACTIONS = {
    State.RUNNING: (
        ("Enter", "Open a shell", "shell"),
        ("x", "Stop, closing its shells", "stop"),
        ("d", "Delete", "delete"),
    ),
    State.STOPPED: (
        ("Enter", "Start and open a shell", "shell"),
        ("s", "Start only", "start"),
        ("a", "Archive to a zip", "archive"),
        ("d", "Delete", "delete"),
    ),
    State.NO_CONTAINER: (("a", "Archive to a zip", "archive"), ("d", "Delete", "delete")),
    State.NO_WORKSPACE: (("d", "Delete", "delete"),),
}
# While an action is under way, its name replaces the state.
BUSY_STYLE = "$accent"

_MEASURING = "…"
_NO_CONTAINER = (
    "Its container cannot be created again, but its files are kept. "
    "To go on, create an engagement with another ID."
)


def only_container(status: EngagementStatus) -> bool:
    """Whether only its container can be deleted: the directory is missing or is not its own."""
    return status.state == State.NO_WORKSPACE or status.foreign or status.mismatched


def has_spare_container(status: EngagementStatus) -> bool:
    """Whether its container can be deleted apart from its data, which `Delete` does not do."""
    return status.state in (State.RUNNING, State.STOPPED) and not only_container(status)


def actions_for(status: EngagementStatus) -> tuple[tuple[str, str, str], ...]:
    found = []
    for key, label, action in ACTIONS[status.state]:
        if action == "delete" and only_container(status):
            label = "Delete the container"
        found.append((key, label, action))
    return tuple(found)


def modes_text(modes: tuple[str, ...]) -> str:
    if not modes:
        return "-"
    return ",".join(modes)


def created_text(status: EngagementStatus) -> str:
    if status.created_at is None:
        return UNKNOWN
    return status.created_at.strftime(DATE_FORMAT)


def built_text(image: Image, now: datetime) -> str:
    built_at = image.built_at.astimezone(now.tzinfo)
    if built_at.date() == now.date():
        return "today " + built_at.strftime("%H:%M")
    return ago(now - built_at)


class Table(DataTable):
    """A table with a row cursor."""

    BINDINGS = [Binding("j", "cursor_down", show=False), Binding("k", "cursor_up", show=False)]

    def __init__(self, columns: tuple[tuple[str, int], ...], **options: str) -> None:
        super().__init__(cursor_type="row", **options)
        for name, width in columns:
            self.add_column(name, width=width, key=name)
        self._shown: list[tuple[tuple[str, str], ...]] = []

    @property
    def selected(self) -> str | None:
        """Key of the selected row. None if there are no rows."""
        if not self.is_valid_row_index(self.cursor_row):
            return None
        return self.ordered_rows[self.cursor_row].key.value

    def fill(self, rows: list[tuple[tuple[str, str], ...]]) -> None:
        """Shows those rows, each cell with its text and its style. The first one is the key.

        The same row stays selected, wherever it is now. Without changes it does nothing: the
        table would flicker.
        """
        if rows == self._shown:
            return
        self._shown = rows
        selected = self.selected
        position = self.cursor_row
        with self.app.batch_update():
            self.clear()
            for index, row in enumerate(rows):
                key = row[0][0]
                self.add_row(*[self._cell(text, style) for text, style in row], key=key)
                if key == selected:
                    position = index
            self.move_cursor(row=max(0, min(position, len(rows) - 1)))

    def select(self, key: str) -> None:
        self.move_cursor(row=self.get_row_index(key))

    def _cell(self, text: str, style: str) -> Text:
        """Cells take Rich text, which does not know the theme's variables."""
        variables = self.app.theme_variables
        words = [variables.get(word.removeprefix("$"), word) for word in style.split()]
        return Text(text, style=" ".join(words), no_wrap=True, overflow="ellipsis")


class EngagementsTable(Table):
    # Not DataTable's own selection: a click on the selected row also triggers that one.
    BINDINGS = [Binding("enter", "screen.shell", show=False)]


class ImagesTable(Table):
    """Without the focus it shows no cursor: nothing depends on its row."""

    def on_mount(self) -> None:
        self.show_cursor = False

    def on_focus(self) -> None:
        self.show_cursor = True

    def on_blur(self) -> None:
        self.show_cursor = False


class ListPanel(Vertical):
    """A table inside its border, with a message under the header when it has no rows."""

    def __init__(self, title: str, table: Table, empty: str, **options: str) -> None:
        super().__init__(classes="panel", **options)
        self.border_title = title
        self._table = table
        self._empty = empty

    def compose(self) -> ComposeResult:
        yield self._table
        yield Static(self._empty, classes="empty")

    def fill(self, rows: list[tuple[tuple[str, str], ...]], empty: str | None = None) -> None:
        """`empty` replaces the usual message for when there are no rows."""
        self._table.fill(rows)
        self.query_one(".empty", Static).update(empty or self._empty)
        self.set_class(not rows, "-empty")


class EngagementsPanel(ListPanel):
    """With a line to filter the table, which only appears when asked for."""

    def compose(self) -> ComposeResult:
        yield from super().compose()
        yield Input(placeholder="Filter by ID, description, state or modes", id="filter")


class KeyHint(Static):
    """A key and what it does. It can also be clicked.

    It is not a `[@click]` link because Textual gives those a color and an underline of its own.
    """

    def __init__(self, key: str = "", label: str = "", action: str = "", width: int = 0) -> None:
        super().__init__()
        self._width = width
        self.change(key, label, action)

    def change(self, key: str, label: str, action: str) -> None:
        self._action = action
        self.update("[bold $accent]{}[/] {}".format(key.ljust(self._width), label))

    async def on_click(self) -> None:
        await self.screen.run_action(self._action)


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

    def compose(self) -> ComposeResult:
        with Vertical(id="facts"):
            yield Static(id="description", markup=False)
            yield Fact("State", "-wide-only", id="state")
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
        self.clear()

    def clear(self) -> None:
        self.border_title = ""
        self._show_parts(False)

    def show(self, status: EngagementStatus, directory: str) -> None:
        """Changed and Files stay pending until `show_usage`, if there is something to measure.

        The state and the actions are left to `show_state`, because they can change on their own.
        """
        self.border_title = status.id
        description = ""
        image = UNKNOWN
        if status.engagement is not None:
            description = status.engagement.description
            image = status.engagement.image_tag
        usage = _MEASURING
        if status.state == State.NO_WORKSPACE:
            usage = UNKNOWN
        warning = status.warning
        if warning is None and status.state == State.NO_CONTAINER:
            warning = _NO_CONTAINER
        self.query_one("#description", Static).update(description)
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

    def show_state(self, status: EngagementStatus, busy: str | None) -> None:
        """`busy` is the name of the action under way, if any: until it ends there are no others."""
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

    def show_usage(self, workspace: Workspace | None) -> None:
        """None if it could not be measured."""
        changed = UNKNOWN
        files = UNKNOWN
        if workspace is not None:
            changed = ago(workspace.idle)
            files = "{}, {}".format(workspace.files, file_size(workspace.size))
        self._change("#changed", changed)
        self._change("#files", files)

    def _change(self, selector: str, value: str | Content) -> None:
        self.query_one(selector, Fact).change(value)

    def _show_parts(self, visible: bool) -> None:
        for part in ("#facts", "#actions"):
            self.query_one(part, Vertical).display = visible
