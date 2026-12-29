"""Main screen: reads the data, and connects the panels, the dialogs and the actions."""

import time
from collections.abc import Callable
from dataclasses import dataclass

from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.screen import Screen
from textual.widgets import DataTable, Static

from hdock.core import clock, tools
from hdock.core.errors import HdockError, HostError, unexpected
from hdock.text import foreign_warning, leftover_warning
from hdock.tui import terminal
from hdock.tui.actions import Action, Actions
from hdock.tui.build import BuildPanel
from hdock.tui.data import Data, read_data
from hdock.tui.detail import Detail, Row, actions_for, commands_for, has_spare_container
from hdock.tui.dialogs import ConfirmScreen, ErrorScreen, NoticeScreen
from hdock.tui.flows import Flows
from hdock.tui.new_dialogs import BuildScreen, New, NewScreen
from hdock.tui.palette import Command, Commands
from hdock.tui.tables import EngagementsPanel, ImagesPanel
from hdock.tui.widgets import KeyHint, is_closing

REFRESH_SECONDS = 5
# How long the second `q` can take.
QUIT_SECONDS = 3


class MainScreen(Screen[None]):
    COMMANDS = {Commands}
    HORIZONTAL_BREAKPOINTS = [(0, "-narrow"), (110, "-wide")]
    VERTICAL_BREAKPOINTS = [(0, "-short"), (30, "-tall")]
    BINDINGS = [
        Binding("s", "start"),
        Binding("x", "stop"),
        Binding("e", "details"),
        Binding("p", "scope"),
        Binding("t", "files"),
        Binding("o", "open_folder"),
        Binding("a", "archive"),
        Binding("d", "delete"),
        Binding("n", "new"),
        Binding("b", "build"),
        Binding("c", "cancel_build"),
        Binding("l", "toggle_output"),
        Binding("slash", "filter"),
        Binding("escape", "clear_filter"),
        Binding("i", "toggle_images"),
        Binding("q", "quit"),
    ]

    # The threads never touch the widgets: they send these messages. `settled` are the actions
    # that had ended when the read started: the data already shows their effect.

    @dataclass
    class Loaded(Message):
        data: Data
        settled: list[Action]

    @dataclass
    class Failed(Message):
        error: HdockError
        settled: list[Action]

    @dataclass
    class Ended(Message):
        action: Action

    @dataclass
    class NotOpened(Message):
        """A folder, in the file manager."""

        error: HdockError

    def __init__(self) -> None:
        super().__init__()
        self._images_panel = ImagesPanel()
        self._detail = Detail()
        self._build_panel = BuildPanel()
        self._flows = Flows(self)
        self._actions = Actions(lambda action: self.post_message(self.Ended(action)))
        self._engagements_panel = EngagementsPanel(self._actions.busy)
        # What was read last. None until the first read ends.
        self._data: Data | None = None
        self._rows: dict[str, Row] = {}
        # The engagement just created, to select it as soon as it is in the list.
        self._created: str | None = None
        # When `q` was pressed for the first time. None if it no longer counts.
        self._quit_asked_at: float | None = None
        self._reading = False
        self._read_again = False
        # Shown already, and not solved since.
        self._last_error: str | None = None

    def compose(self) -> ComposeResult:
        with Horizontal(id="top"):
            with Vertical(id="lists"):
                yield self._engagements_panel
                yield self._images_panel
            yield self._detail
        yield self._build_panel
        with Horizontal(id="keys"):
            yield KeyHint("n", "New", "new")
            yield KeyHint("b", "Build", "build")
            yield KeyHint("/", "Filter", "filter")
            with Horizontal(classes="-wide-only"):
                yield KeyHint("Tab", "Next panel", "app.focus_next")
            with Horizontal(classes="-narrow-only"):
                yield KeyHint("i", "Images", "toggle_images")
            yield KeyHint("Shift+P", "All commands", "app.command_palette")
            yield Static(id="space")
            yield KeyHint("q", "Quit", "quit")

    def on_mount(self) -> None:
        self.reload()
        self.set_interval(REFRESH_SECONDS, self.reload)

    # Data -------------------------------------------------------------------

    def reload(self) -> None:
        """Reads everything again, unless a dialog is open or the last read has not finished."""
        # `is_current` does not work here: it is also true under a dialog.
        if self._reading or self.app.screen is not self:
            return
        self._reading = True
        self._read(self._data is None, self._actions.told)

    @on(BuildPanel.Built)
    def reload_now(self) -> None:
        """For when something has changed: a read already under way may have missed it."""
        if self._reading:
            self._read_again = True
        else:
            self.reload()

    @work(thread=True)
    def _read(self, with_strangers: bool, settled: list[Action]) -> None:
        try:
            self.post_message(self.Loaded(read_data(with_strangers), settled))
        except HdockError as error:
            self.post_message(self.Failed(error, settled))
        except Exception as error:
            self.post_message(self.Failed(unexpected(error), settled))

    @on(Loaded)
    def _loaded(self, event: Loaded) -> None:
        if is_closing(self):
            return
        self._last_error = None
        self._data = event.data
        self._rows = {row.status.id: row for row in event.data.rows}
        self._read_ended(event.settled)
        self._images_panel.show(event.data.images, clock.now())
        for foreign in event.data.foreign:
            self.warn(foreign_warning(foreign))
        for leftover in event.data.leftovers:
            self.warn(leftover_warning(leftover))

    @on(Failed)
    def _failed(self, event: Failed) -> None:
        """The last data stays. The same error is not repeated on every refresh."""
        if is_closing(self):
            return
        if self._data is not None:
            self._read_ended(event.settled)
        else:
            self._reading = False
        message = str(event.error)
        if message == self._last_error:
            return
        self._last_error = message
        exit_code = None
        if isinstance(event.error, HostError) and self._data is None:
            exit_code = event.error.exit_code
        self.show_error(message, exit_code)

    def _read_ended(self, settled: list[Action]) -> None:
        self._reading = False
        for action in settled:
            self._actions.forget(action)
        self._show_engagements()
        if self._read_again:
            self._read_again = False
            self.reload()

    @on(EngagementsPanel.Filtered)
    def _filtered(self) -> None:
        if not is_closing(self):
            self._show_detail()

    def _show_engagements(self) -> None:
        statuses = [row.status for row in self._rows.values()]
        self._engagements_panel.show(statuses, self._created)
        if self._created in self._rows:
            self._created = None
        self._show_detail()

    @on(DataTable.RowHighlighted, "#engagements")
    def _show_detail(self) -> None:
        row = self._selected()
        busy = None
        if row is not None:
            busy = self._actions.busy(row.status.id)
        self._detail.show(row, busy)

    def measure_again(self) -> None:
        """For when its files have probably changed, although nothing else has."""
        self._detail.forget()

    def find(self, engagement_id: str) -> Row | None:
        """None if it is no longer in the list."""
        return self._rows.get(engagement_id)

    def _selected(self) -> Row | None:
        return self._rows.get(self._engagements_panel.table.selected or "")

    def _selected_if_free(self) -> Row | None:
        """None too if something is already being done with it."""
        row = self._selected()
        if row is None or self._actions.busy(row.status.id) is not None:
            return None
        return row

    def warn(self, message: str) -> None:
        self.notify(message, severity="warning", markup=False)

    def show_error(self, message: str, exit_code: int | None = None) -> None:
        """With `exit_code`, closing the dialog closes the TUI too."""

        def closed(_: None) -> None:
            if exit_code is not None:
                self.app.exit(return_code=exit_code)
            else:
                self.reload_now()

        self.app.push_screen(ErrorScreen(message), closed)

    # Actions ----------------------------------------------------------------

    def _do(self, action: str, flow: Callable[[Row], None]) -> None:
        """With the selected engagement, if that action can be used on it now."""
        row = self._selected_if_free()
        if row is not None and any(action == name for _, _, name in actions_for(row.status)):
            flow(row)

    def begin(self, action: Action) -> None:
        self._actions.begin(action)
        self._show_engagements()

    @on(Ended)
    def _action_ended(self, event: Ended) -> None:
        # Left as not reported, `finish` tells its error.
        if is_closing(self):
            return
        event.action.reported = True
        event.action.report(event.action)

    def forget(self, action: Action) -> None:
        """Without waiting for a read that shows its effect."""
        self._actions.forget(action)
        self._show_engagements()

    def action_start(self) -> None:
        self._do("start", self._flows.start)

    def action_stop(self) -> None:
        self._do("stop", self._flows.stop)

    def action_shell(self) -> None:
        self._do("shell", self._flows.open_shell)

    def action_details(self) -> None:
        self._do("details", self._flows.edit_details)

    def action_scope(self) -> None:
        self._do("scope", self._flows.show_scope)

    def action_files(self) -> None:
        self._do("files", self._flows.show_files)

    def action_open_folder(self) -> None:
        self._do("open_folder", self._flows.open_folder)

    @on(NotOpened)
    def _not_opened(self, event: NotOpened) -> None:
        if not is_closing(self):
            self.show_error(str(event.error))

    def action_archive(self) -> None:
        self._do("archive", self._flows.archive)

    def action_delete(self) -> None:
        self._do("delete", self._flows.delete)

    def action_delete_container(self) -> None:
        """Only in the palette: `d` deletes the data too, if there is any."""
        row = self._selected_if_free()
        if row is not None and has_spare_container(row.status):
            self._flows.delete_container(row)

    def action_new(self) -> None:
        # With what was read last: reading it now would leave time to type on this screen.
        data = self._data
        if data is None:
            return
        if data.images:
            screen = NewScreen(data.images, data.workspaces_dir, clock.now(), self._flows.create)
            self.app.push_screen(screen, self._new_closed)
        elif self.is_building():
            message = "There are no images yet. Wait for the build to end."
            self.app.push_screen(NoticeScreen("New engagement", message))
        else:
            self.app.push_screen(
                ConfirmScreen(
                    "New engagement",
                    "There are no images, and an engagement needs one.",
                    "Build an image",
                    "Cancel",
                ),
                self._no_images_closed,
            )

    def _no_images_closed(self, build: bool | None) -> None:
        if build:
            self.action_build()

    def _new_closed(self, new: New | None) -> None:
        if new is not None:
            self._created = new.engagement_id
            self.remove_class("-images")
            self._engagements_panel.table.focus()
            self.notify("{}: created".format(new.engagement_id), markup=False)
        # Even without one: it may have been created and then fail to be logged.
        self.reload_now()
        if new is not None:
            self._flows.created(new)

    # Build ------------------------------------------------------------------

    def is_building(self) -> bool:
        return self._build_panel.is_building

    def action_build(self) -> None:
        if self.is_building():
            self._unfold(True)
        else:
            # Not in a thread: it only looks at the names of the files in hdock's own package.
            self.app.push_screen(BuildScreen(tools.available_modes()), self._modes_chosen)

    def _modes_chosen(self, modes: list[str] | None) -> None:
        if modes is not None:
            self._build_panel.start(modes)
            self._unfold(True)

    def action_cancel_build(self) -> None:
        self._build_panel.ask_to_cancel()

    def action_toggle_output(self) -> None:
        if self._build_panel.build is not None:
            self._unfold(not self.has_class("-output"))

    def _unfold(self, unfolded: bool) -> None:
        self.set_class(unfolded, "-output")
        focused = self.focused
        # The panel with the focus may be the one that disappears.
        if focused is not None and focused.id in ("images", "output"):
            self.remove_class("-images")
            self._engagements_panel.table.focus()
        self._build_panel.show_progress()

    # Keys and palette -------------------------------------------------------

    def action_filter(self) -> None:
        self.remove_class("-images")
        self._engagements_panel.open_filter()

    def action_clear_filter(self) -> None:
        self._engagements_panel.clear_filter()

    def action_toggle_images(self) -> None:
        """Swaps the lists, when there is no room for both."""
        if not self.has_class("-narrow"):
            return
        self.toggle_class("-images")
        shown = self._engagements_panel
        if self.has_class("-images"):
            shown = self._images_panel
        shown.table.focus()

    def commands(self) -> list[Command]:
        """What can be done right now, first with the selected engagement."""
        found = []
        row = self._selected_if_free()
        if row is not None:
            found += commands_for(row.status)
        if self._data is not None:
            found.append(Command("New engagement", "new"))
        found += self._build_panel.commands()
        found += self._engagements_panel.commands()
        found += self._images_panel.commands()
        found.append(Command("Quit", "app.quit"))
        return found

    async def run_command(self, command: Command) -> None:
        """Not on another engagement, if the selected one is gone since the palette was opened."""
        if command.engagement_id in (None, self._engagements_panel.table.selected):
            await self.run_action(command.action)

    # Quitting ---------------------------------------------------------------

    async def action_quit(self) -> None:
        """For `q`, easy to press by mistake: it takes two. A build has its own question."""
        now = time.monotonic()
        asked_at = self._quit_asked_at
        if self.is_building() or (asked_at is not None and now - asked_at <= QUIT_SECONDS):
            self._quit_asked_at = None
            await self.app.action_quit()
            return
        self._quit_asked_at = now
        self.notify("Press q again to quit", timeout=QUIT_SECONDS)

    def stop_build(self) -> None:
        """Asks it to stop, without waiting for it."""
        if self._build_panel.build is not None:
            self._build_panel.build.cancel()

    async def finish(self) -> None:
        """With the interface already closed, waits for what is under way and says how it ends.

        Raises `HdockError` if any action fails.
        """
        build = self._build_panel.untold
        if build is not None and not build.ended.is_set():
            terminal.write("Stopping the build…")
        try:
            await self._actions.finish()
        finally:
            if build is not None:
                await build.wait()
        if build is not None and build.image is not None:
            terminal.write("The build had already finished: " + build.image.tag)
