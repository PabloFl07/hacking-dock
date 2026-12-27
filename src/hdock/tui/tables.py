"""The two lists of the main screen: the engagements, with their filter, and the images."""

import unicodedata
from collections.abc import Callable
from datetime import datetime

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.message import Message
from textual.widgets import DataTable, Input, Static

from hdock.core import images
from hdock.core.images import Image
from hdock.core.inventory import EngagementStatus
from hdock.text import image_size, modes_text
from hdock.tui.palette import Command
from hdock.tui.widgets import BUSY_STYLE, STATE_STYLES, built_text, created_text, is_closing

# The text of each cell, and its style.
Row = tuple[tuple[str, str], ...]


class Table(DataTable):
    """A table with a row cursor."""

    BINDINGS = [Binding("j", "cursor_down", show=False), Binding("k", "cursor_up", show=False)]

    def __init__(self, columns: tuple[tuple[str, int], ...], **options: str) -> None:
        super().__init__(cursor_type="row", **options)
        self._widths = columns
        self._shown: list[Row] = []

    def on_mount(self) -> None:
        # Not before: Textual needs the application to measure them.
        for name, width in self._widths:
            self.add_column(name, width=width, key=name)

    @property
    def selected(self) -> str | None:
        """Key of the selected row. None if there are no rows."""
        if not self.is_valid_row_index(self.cursor_row):
            return None
        return self.ordered_rows[self.cursor_row].key.value

    def fill(self, rows: list[Row]) -> None:
        """Shows those rows. The text of their first cell is the key.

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
        self.table = table
        self._empty = empty

    def compose(self) -> ComposeResult:
        yield self.table
        yield Static(self._empty, classes="empty")

    def fill(self, rows: list[Row], empty: str | None = None) -> None:
        """`empty` replaces the usual message for when there are no rows."""
        self.table.fill(rows)
        self.query_one(".empty", Static).update(empty or self._empty)
        self.set_class(not rows, "-empty")


class ImagesPanel(ListPanel):
    def __init__(self) -> None:
        columns = (("Tag", 30), ("Modes", 10), ("Built", 16), ("Size", 8))
        super().__init__(
            "Images",
            ImagesTable(columns, id="images"),
            "There are no images. Press b to build one.",
            id="images-panel",
        )

    def show(self, found: list[Image], now: datetime) -> None:
        self.fill([_image_cells(image, now) for image in found])

    def commands(self) -> list[Command]:
        # With room for both lists there is nothing to swap.
        if not self.screen.has_class("-narrow"):
            return []
        text = "Show the images"
        if self.screen.has_class("-images"):
            text = "Show the engagements"
        return [Command(text, "toggle_images")]


class EngagementsPanel(ListPanel):
    """With a line to filter the table, which only appears when asked for.

    `busy` says what is being done with an engagement, if anything.
    """

    class Filtered(Message):
        """The filter has changed, and maybe the selected row too."""

    def __init__(self, busy: Callable[[str], str | None]) -> None:
        columns = (("ID", 16), ("State", 16), ("Modes", 10), ("Created", 22))
        super().__init__(
            "Engagements",
            EngagementsTable(columns, id="engagements"),
            "There are no engagements. Press n to create one.",
            id="engagements-panel",
        )
        self._busy = busy
        self._filter = ""
        # All of them, also those that the filter hides.
        self._statuses: list[EngagementStatus] = []

    def compose(self) -> ComposeResult:
        yield from super().compose()
        yield Input(placeholder="Filter by ID, description, state or modes", id="filter")

    def show(self, statuses: list[EngagementStatus], created: str | None) -> None:
        """`created` is a new one, to be selected. If the filter hides it, it is removed."""
        self._statuses = statuses
        new = [status for status in statuses if status.id == created]
        if new and not _matches(new[0], self._filter):
            self._close_filter()
        self._show_matching()
        if new:
            self.table.select(new[0].id)

    def open_filter(self) -> None:
        self.add_class("-filter")
        self.query_one("#filter", Input).focus()

    def clear_filter(self) -> None:
        if self.has_class("-filter"):
            self._close_filter()
            self._show_matching()
            self.post_message(self.Filtered())

    def commands(self) -> list[Command]:
        found = [Command("Filter the engagements", "filter")]
        if self._filter:
            found.append(Command("Remove the filter", "clear_filter"))
        return found

    @on(Input.Changed, "#filter")
    def _filter_changed(self, event: Input.Changed) -> None:
        if is_closing(self):
            return
        self._filter = event.value.strip()
        # Here and not in the screen: the table must be ready before Enter takes the focus to it.
        self._show_matching()
        self.post_message(self.Filtered())

    @on(Input.Submitted, "#filter")
    def _filter_accepted(self) -> None:
        if self._filter:
            self.table.focus()
        else:
            self.clear_filter()

    def _show_matching(self) -> None:
        rows = [
            _engagement_cells(status, self._busy(status.id))
            for status in self._statuses
            if _matches(status, self._filter)
        ]
        self.border_title = "Engagements"
        empty = None
        if self._filter:
            self.border_title = "Engagements, {} of {}".format(len(rows), len(self._statuses))
            if self._statuses:
                empty = "No engagements match the filter."
        self.fill(rows, empty)

    def _close_filter(self) -> None:
        self._filter = ""
        field = self.query_one("#filter", Input)
        if field.has_focus:
            self.table.focus()
        with self.prevent(Input.Changed):
            field.value = ""
        self.remove_class("-filter")


def _matches(status: EngagementStatus, text: str) -> bool:
    values = [status.id, status.state.value, ",".join(status.modes)]
    if status.engagement is not None:
        values.append(status.engagement.description)
    return any(_plain(text) in _plain(value) for value in values)


def _plain(text: str) -> str:
    """Without accents or uppercase, to compare."""
    letters = unicodedata.normalize("NFKD", text)
    return "".join(letter for letter in letters if not unicodedata.combining(letter)).casefold()


def _engagement_cells(status: EngagementStatus, busy: str | None) -> Row:
    state = (status.state.value, STATE_STYLES[status.state])
    if busy is not None:
        state = (busy, BUSY_STYLE)
    return (
        (status.id, ""),
        state,
        (modes_text(status.modes), "$muted"),
        (created_text(status), "$muted"),
    )


def _image_cells(image: Image, now: datetime) -> Row:
    style = "$muted"
    if images.is_outdated(image):
        style = "$warning"
    return (
        (image.tag, ""),
        (modes_text(image.modes), "$muted"),
        (built_text(image, now), style),
        (image_size(image), "$muted"),
    )
