"""Main screen: the engagements, the images and what is done with the selected engagement."""

import asyncio
import os
import signal
import sys
import threading
import time
import unicodedata
from collections.abc import Callable
from contextvars import copy_context
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.screen import Screen
from textual.widgets import DataTable, Input, Static

from hdock.constants import APP_NAME
from hdock.core import engagements, images, paths, tools, workspaces
from hdock.core.engagements import ActionResult, EngagementStatus, ForeignDir, State
from hdock.core.errors import HdockError, HostError
from hdock.core.images import Image
from hdock.core.workspaces import Archive, Workspace
from hdock.text import image_size
from hdock.tui.build import Build, BuildPanel
from hdock.tui.dialogs import (
    ArchivedScreen,
    BuildScreen,
    ConfirmScreen,
    DeleteAnswer,
    DeleteScreen,
    ErrorScreen,
    NewScreen,
    NoticeScreen,
)
from hdock.tui.palette import Commands
from hdock.tui.widgets import (
    BUSY_STYLE,
    STATE_STYLES,
    Detail,
    EngagementsPanel,
    EngagementsTable,
    ImagesTable,
    KeyHint,
    ListPanel,
    Table,
    actions_for,
    built_text,
    created_text,
    has_spare_container,
    modes_text,
    only_container,
)

REFRESH_SECONDS = 5
BUILD_REFRESH_SECONDS = 0.25
# How long the second `q` can take.
QUIT_SECONDS = 3


@dataclass(frozen=True)
class _Row:
    status: EngagementStatus
    directory: str


# Without `eq`: two of them are never the same one, even with the same data.
@dataclass(eq=False)
class _Action:
    """An action under way. Its thread writes it, and it outlives the screen."""

    engagement_id: str
    # Such as "stopping".
    name: str
    operation: Callable[[str], ActionResult | Archive]
    # Tells the user how it ended.
    report: Callable[["_Action"], None]
    result: ActionResult | Archive | None = None
    error: HdockError | None = None
    ended: threading.Event = field(default_factory=threading.Event)
    # Whether the user has already been told how it ended.
    reported: bool = False


@dataclass(frozen=True)
class Command:
    """An entry of the palette. `engagement_id` is None if it does not depend on any."""

    text: str
    action: str
    engagement_id: str | None = None


class MainScreen(Screen[None]):
    COMMANDS = {Commands}
    HORIZONTAL_BREAKPOINTS = [(0, "-narrow"), (110, "-wide")]
    VERTICAL_BREAKPOINTS = [(0, "-short"), (30, "-tall")]
    BINDINGS = [
        Binding("s", "start"),
        Binding("x", "stop"),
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

    # The threads never touch the widgets: they send these messages.

    @dataclass
    class Loaded(Message):
        rows: list[_Row]
        images: list[Image]
        workspaces_dir: str
        foreign: list[ForeignDir]
        # The actions that had ended when the read started: the rows already show their effect.
        settled: list[_Action]

    @dataclass
    class Failed(Message):
        error: HdockError
        settled: list[_Action]

    @dataclass
    class Measured(Message):
        """`workspace` is None if it could not be measured."""

        row: _Row
        workspace: Workspace | None

    @dataclass
    class Checked(Message):
        """Whether an engagement can be deleted. `workspace` is None if there is none left."""

        dialog: DeleteScreen
        workspace: Workspace | None
        error: HdockError | None

    @dataclass
    class Ended(Message):
        action: _Action

    def __init__(self) -> None:
        super().__init__()
        self._rows: dict[str, _Row] = {}
        self._images: list[Image] = []
        self._workspaces_dir = ""
        # They stay until a later read shows their effect.
        self._actions: list[_Action] = []
        # The engagement just created, to select it as soon as it is in the list.
        self._created: str | None = None
        # What the engagements are filtered by. Empty without a filter.
        self._filter = ""
        # When `q` was pressed for the first time. None if it no longer counts.
        self._quit_asked_at: float | None = None
        # The last one, under way or not.
        self._last_build: Build | None = None
        # What the detail shows: the row and the action under way.
        self._detailed: _Row | None = None
        self._detailed_action: str | None = None
        self._reading = False
        self._read_again = False
        self._ready = False
        # Shown already, and not solved since.
        self._last_error: str | None = None

    def compose(self) -> ComposeResult:
        with Horizontal(id="top"):
            with Vertical(id="lists"):
                yield EngagementsPanel(
                    "Engagements",
                    EngagementsTable(
                        (("ID", 16), ("State", 16), ("Modes", 10), ("Created", 22)),
                        id="engagements",
                    ),
                    "There are no engagements. Press n to create one.",
                    id="engagements-panel",
                )
                yield ListPanel(
                    "Images",
                    ImagesTable(
                        (("Tag", 30), ("Modes", 10), ("Built", 16), ("Size", 8)), id="images"
                    ),
                    "There are no images. Press b to build one.",
                    id="images-panel",
                )
            yield Detail(id="detail", classes="panel")
        yield BuildPanel()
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
        self.set_interval(BUILD_REFRESH_SECONDS, self._show_build)

    # Data -------------------------------------------------------------------

    def reload(self) -> None:
        """Reads everything again, unless a dialog is open or the last read has not finished."""
        # `is_current` does not work here: it is also true under a dialog.
        if self._reading or self.app.screen is not self:
            return
        self._reading = True
        settled = [action for action in self._actions if action.reported]
        self._read(not self._ready, settled)

    def _reload_now(self) -> None:
        """For when something has changed: a read already under way may have missed it."""
        if self._reading:
            self._read_again = True
        else:
            self.reload()

    @work(thread=True)
    def _read(self, with_foreign: bool, settled: list[_Action]) -> None:
        try:
            rows = [
                _Row(status, _short_path(paths.workspace_dir(status.id)))
                for status in engagements.list_all()
            ]
            foreign = []
            if with_foreign:
                foreign = engagements.foreign_dirs()
            workspaces_dir = _short_path(paths.load_settings().workspaces_dir)
            self.post_message(
                self.Loaded(rows, images.list_all(), workspaces_dir, foreign, settled)
            )
        except HdockError as error:
            self.post_message(self.Failed(error, settled))
        except Exception as error:
            self.post_message(self.Failed(_unexpected(error), settled))

    @on(Loaded)
    def _loaded(self, event: Loaded) -> None:
        if self._closing_down():
            return
        self._ready = True
        self._last_error = None
        self._rows = {row.status.id: row for row in event.rows}
        self._images = event.images
        self._workspaces_dir = event.workspaces_dir
        self._read_ended(event.settled)
        now = _now()
        self.query_one("#images-panel", ListPanel).fill(
            [_image_cells(image, now) for image in event.images]
        )
        for foreign in event.foreign:
            self._warn(
                "{} is not an {} workspace ({}), so it is ignored.".format(
                    foreign.path.name, APP_NAME, foreign.reason
                )
            )

    @on(Failed)
    def _failed(self, event: Failed) -> None:
        """The last data stays. The same error is not repeated on every refresh."""
        if self._closing_down():
            return
        if self._ready:
            self._read_ended(event.settled)
        else:
            self._reading = False
        message = str(event.error)
        if message == self._last_error:
            return
        self._last_error = message
        exit_code = None
        if isinstance(event.error, HostError) and not self._ready:
            exit_code = event.error.exit_code
        self._show_error(message, exit_code)

    def _read_ended(self, settled: list[_Action]) -> None:
        self._reading = False
        for action in settled:
            self._actions.remove(action)
        self._show_engagements()
        if self._read_again:
            self._read_again = False
            self.reload()

    def _show_engagements(self) -> None:
        created = self._rows.get(self._created or "")
        if created is not None and not _matches(created.status, self._filter):
            self._close_filter()
        cells = [
            _engagement_cells(row.status, self._busy(engagement_id))
            for engagement_id, row in self._rows.items()
            if _matches(row.status, self._filter)
        ]
        title = "Engagements"
        empty = None
        if self._filter:
            title = "Engagements, {} of {}".format(len(cells), len(self._rows))
            if self._rows:
                empty = "No engagements match the filter."
        panel = self.query_one("#engagements-panel", ListPanel)
        panel.border_title = title
        panel.fill(cells, empty)
        if self._created in self._rows:
            self.query_one("#engagements", Table).select(self._created)
            self._created = None
        self._update_detail()

    def _busy(self, engagement_id: str) -> str | None:
        """What is being done with that engagement, such as `stopping…`."""
        for action in self._actions:
            if action.engagement_id == engagement_id:
                return action.name + "…"
        return None

    def _show_error(self, message: str, exit_code: int | None = None) -> None:
        """With `exit_code`, closing the dialog closes the TUI too."""

        def closed(_: None) -> None:
            if exit_code is not None:
                self.app.exit(return_code=exit_code)
            else:
                self._reload_now()

        self.app.push_screen(ErrorScreen(message), closed)

    # Filter -----------------------------------------------------------------

    def action_filter(self) -> None:
        self.remove_class("-images")
        self.add_class("-filter")
        self.query_one("#filter", Input).focus()

    @on(Input.Changed, "#filter")
    def _filter_changed(self, event: Input.Changed) -> None:
        self._filter = event.value.strip()
        self._show_engagements()

    @on(Input.Submitted, "#filter")
    def _filter_accepted(self) -> None:
        if self._filter:
            self.query_one("#engagements", Table).focus()
        else:
            self.action_clear_filter()

    def action_clear_filter(self) -> None:
        if self.has_class("-filter"):
            self._close_filter()
            self._show_engagements()

    def _close_filter(self) -> None:
        self._filter = ""
        field = self.query_one("#filter", Input)
        if field.has_focus:
            self.query_one("#engagements", Table).focus()
        with self.prevent(Input.Changed):
            field.value = ""
        self.remove_class("-filter")

    # Detail -----------------------------------------------------------------

    @on(DataTable.RowHighlighted, "#engagements")
    def _row_changed(self) -> None:
        self._update_detail()

    def _update_detail(self) -> None:
        """Without changes it does nothing: measuring goes through all the files."""
        row = self._selected()
        action = None
        if row is not None:
            action = self._busy(row.status.id)
        same_row = row == self._detailed
        if same_row and action == self._detailed_action:
            return
        self._detailed = row
        self._detailed_action = action
        detail = self.query_one(Detail)
        if row is None:
            detail.clear()
            return
        if not same_row:
            detail.show(row.status, row.directory)
            if row.status.state != State.NO_WORKSPACE:
                self._measure(row)
        detail.show_state(row.status, action)

    def _selected(self) -> _Row | None:
        return self._rows.get(self.query_one("#engagements", Table).selected or "")

    @work(thread=True)
    def _measure(self, row: _Row) -> None:
        try:
            workspace = workspaces.describe(row.status)
        except (HdockError, OSError):
            # It may have been deleted in the meantime: the next refresh will tell.
            workspace = None
        self.post_message(self.Measured(row, workspace))

    @on(Measured)
    def _measured(self, event: Measured) -> None:
        if self._closing_down():
            return
        # By now another one may be selected.
        if event.row == self._detailed:
            self.query_one(Detail).show_usage(event.workspace)

    # Actions ----------------------------------------------------------------

    def _target(self, action: str) -> str | None:
        """The selected engagement, if that action can be used on it now."""
        row = self._selected()
        if row is None or self._busy(row.status.id) is not None:
            return None
        if all(action != allowed for _, _, allowed in actions_for(row.status)):
            return None
        return row.status.id

    def action_start(self) -> None:
        engagement_id = self._target("start")
        if engagement_id is not None:
            report = self._change_reporter("running", "was already running")
            self._begin(_Action(engagement_id, "starting", engagements.start, report))

    def action_stop(self) -> None:
        engagement_id = self._target("stop")
        if engagement_id is not None:
            report = self._change_reporter("stopped", "was already stopped")
            self._begin(_Action(engagement_id, "stopping", engagements.stop, report))

    def action_new(self) -> None:
        # With what was read last: reading it now would leave time to type on this screen.
        if not self._ready:
            return
        if self._images:
            screen = NewScreen(self._images, self._workspaces_dir, _now(), self._create)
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

    def _create(self, dialog: NewScreen, engagement_id: str, image: Image, text: str) -> None:
        def operation(engagement_id: str) -> ActionResult:
            engagements.create(engagement_id, image, text)
            return ActionResult(changed=True)

        def report(action: _Action) -> None:
            if action.error is not None:
                # If the ID was taken, the engagement that has it is not being created.
                self._actions.remove(action)
                self._show_engagements()
                dialog.show_problem(str(action.error))
            else:
                dialog.close_with(engagement_id)

        self._begin(_Action(engagement_id, "creating", operation, report))

    def _new_closed(self, engagement_id: str | None) -> None:
        if engagement_id is not None:
            self._created = engagement_id
            self.remove_class("-images")
            self.query_one("#engagements", Table).focus()
            self.notify("{}: created".format(engagement_id), markup=False)
        # Even without an ID: it may have been created and then fail to be logged.
        self._reload_now()

    def action_archive(self) -> None:
        engagement_id = self._target("archive")
        if engagement_id is not None:
            self._archive(engagement_id)

    def _archive(self, engagement_id: str) -> None:
        def report(action: _Action) -> None:
            if action.error is not None:
                self._show_error(str(action.error))
                return
            # It has changed nothing, so there is no need to wait for another read.
            self._actions.remove(action)
            self._show_engagements()
            row = self._rows.get(engagement_id)
            deletable = row is not None and not only_container(row.status)
            path = _short_path(action.result.path)

            def closed(delete: bool | None) -> None:
                if delete:
                    self._ask_to_delete(row, archived=True)

            self.app.push_screen(
                ArchivedScreen(engagement_id, action.result, path, deletable), closed
            )

        self._begin(_Action(engagement_id, "archiving", workspaces.archive, report))

    def action_delete(self) -> None:
        engagement_id = self._target("delete")
        if engagement_id is None:
            return
        row = self._rows[engagement_id]
        if only_container(row.status):
            self._ask_to_delete_container(engagement_id)
        else:
            self._ask_to_delete(row, archived=False)

    def _ask_to_delete(self, row: _Row, archived: bool) -> None:
        engagement_id = row.status.id

        def closed(answer: DeleteAnswer | HdockError | None) -> None:
            if isinstance(answer, HdockError):
                self._show_error(str(answer))
            elif answer == DeleteAnswer.DELETE:
                report = self._change_reporter("deleted", "deleted")
                self._begin(_Action(engagement_id, "deleting", _delete, report))
            elif answer == DeleteAnswer.ARCHIVE:
                self._archive(engagement_id)

        def check(dialog: DeleteScreen) -> None:
            self._check(dialog, engagement_id)

        self.app.push_screen(DeleteScreen(row.status, row.directory, archived, check), closed)

    @work(thread=True)
    def _check(self, dialog: DeleteScreen, engagement_id: str) -> None:
        workspace = None
        problem = None
        try:
            workspace = workspaces.check_deletable(engagement_id)
        except HdockError as error:
            problem = error
        except Exception as error:
            problem = _unexpected(error)
        self.post_message(self.Checked(dialog, workspace, problem))

    @on(Checked)
    def _checked(self, event: Checked) -> None:
        # It may have been closed without waiting.
        if self._closing_down() or event.dialog not in self.app.screen_stack:
            return
        if event.error is not None:
            event.dialog.close_with(event.error)
        elif event.workspace is None:
            event.dialog.close_with(HdockError("It no longer has a workspace."))
        else:
            event.dialog.show(event.workspace)

    def action_delete_container(self) -> None:
        """Only in the palette: `d` deletes the data too, if there is any."""
        row = self._selected()
        if row is None or self._busy(row.status.id) is not None:
            return
        if has_spare_container(row.status):
            self._ask_to_delete_container(row.status.id)

    def _ask_to_delete_container(self, engagement_id: str) -> None:
        def closed(accepted: bool | None) -> None:
            if accepted:
                report = self._change_reporter("container deleted", "had no container already")
                action = _Action(engagement_id, "deleting", engagements.remove_container, report)
                self._begin(action)

        self.app.push_screen(
            ConfirmScreen(
                "Delete the container of " + engagement_id,
                "Anything in the container outside /workspace will be lost. "
                "No directory is touched.",
                "Delete the container",
                "Keep it",
                danger=True,
            ),
            closed,
        )

    def _begin(self, action: _Action) -> None:
        self._actions.append(action)
        # Not a Textual worker: on quitting, it cancels those whose thread has not started yet.
        context = copy_context()
        threading.Thread(target=context.run, args=(self._run_action, action)).start()
        self._show_engagements()

    def _run_action(self, action: _Action) -> None:
        try:
            action.result = action.operation(action.engagement_id)
        except HdockError as error:
            action.error = error
        except Exception as error:
            action.error = _unexpected(error)
        finally:
            action.ended.set()
        self.post_message(self.Ended(action))

    def _closing_down(self) -> bool:
        """Whether Textual is already removing the widgets: it still delivers messages meanwhile.

        An action that ends then is left as not reported, and `finish` tells its error.
        """
        return not self.app.is_running

    @on(Ended)
    def _action_ended(self, event: Ended) -> None:
        if self._closing_down():
            return
        event.action.reported = True
        event.action.report(event.action)

    def _change_reporter(self, done: str, unchanged: str) -> Callable[[_Action], None]:
        """For the actions on an engagement of the list. `unchanged` is for when it already was."""

        def report(action: _Action) -> None:
            if action.error is not None:
                self._show_error(str(action.error))
                return
            text = unchanged
            if action.result.changed:
                text = done
            self.notify("{}: {}".format(action.engagement_id, text), markup=False)
            if action.result.warning is not None:
                self._warn(action.result.warning)
            self._reload_now()

        return report

    async def finish(self) -> None:
        """With the interface already closed, waits for what is under way and says how it ends.

        Raises `HdockError` if any action fails.
        """
        build = self._last_build
        stopping = build is not None and not build.reported
        if stopping and not build.ended.is_set():
            _write("Stopping the build…")
        try:
            await self._finish_actions()
        finally:
            while stopping and not build.ended.is_set():
                await asyncio.sleep(0.05)
        if stopping and build.image is not None:
            _write("The build had already finished: " + build.image.tag)

    async def _finish_actions(self) -> None:
        errors = []
        for action in self._actions:
            if action.reported:
                continue
            if not action.ended.is_set():
                _write("Finishing: {} {}…".format(action.name, action.engagement_id))
            while not action.ended.is_set():
                # Without blocking, so that Ctrl+C still works.
                await asyncio.sleep(0.05)
            if action.error is not None:
                errors.append(str(action.error))
            elif isinstance(action.result, Archive):
                _write_archive(action.result)
            elif action.result.warning is not None:
                _write("Warning: " + action.result.warning)
        if errors:
            raise HdockError("\n".join(errors))

    def action_shell(self) -> None:
        """Lends the terminal to the shell. It blocks the TUI, not the threads."""
        engagement_id = self._target("shell")
        if engagement_id is None:
            return
        result = None
        problem = None
        with self.app.suspend():
            # asyncio takes Ctrl+C to close the application. Here it only interrupts the shell.
            handler = signal.getsignal(signal.SIGINT)
            try:
                signal.signal(signal.SIGINT, signal.default_int_handler)
                result = engagements.open_shell(
                    engagement_id,
                    os.environ.get("TERM", ""),
                    os.environ.get("COLORTERM", ""),
                    lambda ready: _write_ready(engagement_id, ready),
                )
            except HdockError as error:
                problem = str(error)
            except KeyboardInterrupt:
                problem = "The shell of {} was interrupted with Ctrl+C.".format(engagement_id)
            except Exception as error:
                problem = str(_unexpected(error))
            finally:
                signal.signal(signal.SIGINT, handler)
        # Its files have probably changed, although nothing else has.
        self._detailed = None
        if problem is not None:
            self._show_error(problem)
            return
        if result.warning is not None:
            self._warn(result.warning)
        if not result.running:
            self._warn(
                "{}: the session was cut off: the container is no longer running.".format(
                    engagement_id
                )
            )
        self._reload_now()

    def _warn(self, message: str) -> None:
        self.notify(message, severity="warning", markup=False)

    # Build ------------------------------------------------------------------

    def is_building(self) -> bool:
        return self._last_build is not None and not self._last_build.ended.is_set()

    def stop_build(self) -> None:
        """Asks it to stop, without waiting for it."""
        if self._last_build is not None:
            self._last_build.cancel()

    def action_build(self) -> None:
        if self.is_building():
            self._unfold(True)
        else:
            # Not in a thread: it only looks at the names of the files in hdock's own package.
            self.app.push_screen(BuildScreen(tools.available_modes()), self._modes_chosen)

    def _modes_chosen(self, modes: list[str] | None) -> None:
        if modes is None:
            return
        self._last_build = Build(modes)
        self._last_build.start()
        self.query_one(BuildPanel).clear()
        self.add_class("-has-build")
        self._unfold(True)

    def action_cancel_build(self) -> None:
        build = self._last_build
        if not self.is_building() or build.cancelled:
            return

        def answered(accepted: bool | None) -> None:
            if accepted:
                build.cancel()
                self._show_build()

        self.app.push_screen(
            ConfirmScreen(
                "Cancel the build",
                "What it has done so far is lost.",
                "Cancel the build",
                "Keep building",
                danger=True,
            ),
            answered,
        )

    def action_toggle_output(self) -> None:
        if self._last_build is not None:
            self._unfold(not self.has_class("-output"))

    def _unfold(self, unfolded: bool) -> None:
        self.set_class(unfolded, "-output")
        focused = self.focused
        # The panel with the focus may be the one that disappears.
        if focused is not None and focused.id in ("images", "output"):
            self.remove_class("-images")
            self.query_one("#engagements", Table).focus()
        self._show_build()

    def _show_build(self) -> None:
        """The build does not call the screen: this looks at it from time to time."""
        build = self._last_build
        if build is None or self._closing_down():
            return
        ended = build.ended.is_set() and not build.reported
        if ended and build.error is not None:
            # So that the cause is in sight.
            self.add_class("-output")
        self.query_one(BuildPanel).show(build)
        if not ended:
            return
        build.reported = True
        if build.image is not None:
            self.notify("{}: built".format(build.image.tag), markup=False)
            self._reload_now()

    # Palette ----------------------------------------------------------------

    def commands(self) -> list[Command]:
        """What can be done right now, first with the selected engagement."""
        found = []
        row = self._selected()
        if row is not None and self._busy(row.status.id) is None:
            engagement_id = row.status.id
            options = [(label, action) for _, label, action in actions_for(row.status)]
            if has_spare_container(row.status):
                options.append(("Delete only the container", "delete_container"))
            for label, action in options:
                found.append(Command("{}: {}".format(engagement_id, label), action, engagement_id))
        if self._ready:
            found.append(Command("New engagement", "new"))
        if not self.is_building():
            found.append(Command("Build an image", "build"))
        if self._last_build is not None:
            text = "Show the output of the build"
            if self.has_class("-output"):
                text = "Hide the output of the build"
            found.append(Command(text, "toggle_output"))
        if self.is_building() and not self._last_build.cancelled:
            found.append(Command("Cancel the build", "cancel_build"))
        found.append(Command("Filter the engagements", "filter"))
        if self._filter:
            found.append(Command("Remove the filter", "clear_filter"))
        if self.has_class("-narrow"):
            text = "Show the images"
            if self.has_class("-images"):
                text = "Show the engagements"
            found.append(Command(text, "toggle_images"))
        found.append(Command("Quit", "app.quit"))
        return found

    async def run_command(self, command: Command) -> None:
        """Not on another engagement, if the selected one is gone since the palette was opened."""
        selected = self.query_one("#engagements", Table).selected
        if command.engagement_id in (None, selected):
            await self.run_action(command.action)

    # Keys -------------------------------------------------------------------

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

    def action_toggle_images(self) -> None:
        """Swaps the lists, when there is no room for both."""
        if not self.has_class("-narrow"):
            return
        self.toggle_class("-images")
        shown = "#engagements"
        if self.has_class("-images"):
            shown = "#images"
        self.query_one(shown, Table).focus()


def _matches(status: EngagementStatus, text: str) -> bool:
    values = [status.id, status.state.value, ",".join(status.modes)]
    if status.engagement is not None:
        values.append(status.engagement.description)
    return any(_plain(text) in _plain(value) for value in values)


def _plain(text: str) -> str:
    """Without accents or uppercase, to compare."""
    letters = unicodedata.normalize("NFKD", text)
    return "".join(letter for letter in letters if not unicodedata.combining(letter)).casefold()


def _engagement_cells(status: EngagementStatus, busy: str | None) -> tuple[tuple[str, str], ...]:
    state = (status.state.value, STATE_STYLES[status.state])
    if busy is not None:
        state = (busy, BUSY_STYLE)
    return (
        (status.id, ""),
        state,
        (modes_text(status.modes), "$muted"),
        (created_text(status), "$muted"),
    )


def _image_cells(image: Image, now: datetime) -> tuple[tuple[str, str], ...]:
    style = "$muted"
    if images.is_outdated(image):
        style = "$warning"
    return (
        (image.tag, ""),
        (modes_text(image.modes), "$muted"),
        (built_text(image, now), style),
        (image_size(image), "$muted"),
    )


def _delete(engagement_id: str) -> ActionResult:
    workspaces.delete(engagement_id)
    return ActionResult(changed=True)


def _short_path(path: Path) -> str:
    home = str(Path.home()) + "/"
    text = str(path)
    if text.startswith(home):
        return "~/" + text.removeprefix(home)
    return text


def _unexpected(error: Exception) -> HdockError:
    return HdockError("Unexpected error: {!r}".format(error))


def _write(text: str) -> None:
    """On the terminal itself, while the interface is not on it."""
    print(text, file=sys.stderr, flush=True)


def _write_ready(engagement_id: str, result: ActionResult) -> None:
    """The same as the CLI: the shell is about to take the terminal."""
    if result.changed:
        _write("{}: running".format(engagement_id))
    if result.warning is not None:
        _write("Warning: " + result.warning)


def _write_archive(archive: Archive) -> None:
    """The same as the CLI: there is no longer a dialog to show it."""
    _write("Archive: " + str(archive.path))
    _write("SHA-256: " + archive.sha256)
    _write("Warning: the archive is not encrypted.")
    if archive.skipped:
        _write(
            "Warning: a zip cannot hold these items, so they are not in it: "
            + ", ".join(archive.skipped)
        )
    if archive.renamed:
        _write(
            "Warning: a zip cannot hold these names, so they are written like this: "
            + ", ".join(archive.renamed)
        )


def _now() -> datetime:
    """Local time with its time zone."""
    return datetime.now().astimezone()
