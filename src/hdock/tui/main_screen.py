"""Main screen: the engagements, the images and what is done with the selected engagement."""

import asyncio
import os
import signal
import sys
import threading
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
from textual.widgets import DataTable, Static

from hdock.constants import APP_NAME
from hdock.core import engagements, images, paths, workspaces
from hdock.core.engagements import ActionResult, EngagementStatus, ForeignDir, State
from hdock.core.errors import HdockError, HostError
from hdock.core.images import Image
from hdock.core.workspaces import Workspace
from hdock.text import ago, image_size
from hdock.tui.dialogs import ErrorScreen
from hdock.tui.widgets import (
    ACTIONS,
    BUSY_STYLE,
    STATE_STYLES,
    Detail,
    EngagementsTable,
    ImagesTable,
    KeyHint,
    ListPanel,
    Table,
    created_text,
    modes_text,
)

REFRESH_SECONDS = 5


@dataclass(frozen=True)
class _Row:
    status: EngagementStatus
    directory: str


@dataclass
class _Action:
    """An action under way. Its thread writes it, and it outlives the screen."""

    engagement_id: str
    # "stopping", and how it ends: "stopped" or, if it already was, "was already stopped".
    name: str
    done: str
    unchanged: str
    operation: Callable[[str], ActionResult]
    result: ActionResult | None = None
    error: HdockError | None = None
    ended: threading.Event = field(default_factory=threading.Event)
    # Whether the user has already been told how it ended.
    reported: bool = False


class MainScreen(Screen[None]):
    HORIZONTAL_BREAKPOINTS = [(0, "-narrow"), (110, "-wide")]
    VERTICAL_BREAKPOINTS = [(0, "-short"), (30, "-tall")]
    BINDINGS = [
        Binding("s", "start"),
        Binding("x", "stop"),
        Binding("i", "toggle_images"),
        Binding("q", "app.quit"),
    ]

    # The threads never touch the widgets: they send these messages.

    @dataclass
    class Loaded(Message):
        rows: list[_Row]
        images: list[Image]
        foreign: list[ForeignDir]
        # The actions that had ended when the read started: the rows already show their effect.
        settled: list[str]

    @dataclass
    class Failed(Message):
        error: HdockError
        settled: list[str]

    @dataclass
    class Measured(Message):
        """`workspace` is None if it could not be measured."""

        row: _Row
        workspace: Workspace | None

    @dataclass
    class Ended(Message):
        action: _Action

    def __init__(self) -> None:
        super().__init__()
        self._rows: dict[str, _Row] = {}
        # By engagement. They stay until a later read shows their effect.
        self._actions: dict[str, _Action] = {}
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
                yield ListPanel(
                    "Engagements",
                    EngagementsTable(
                        (("ID", 16), ("State", 16), ("Modes", 10), ("Created", 22)),
                        id="engagements",
                    ),
                    "There are no engagements.",
                    id="engagements-panel",
                )
                yield ListPanel(
                    "Images",
                    ImagesTable(
                        (("Tag", 30), ("Modes", 10), ("Built", 16), ("Size", 8)), id="images"
                    ),
                    "There are no images.",
                    id="images-panel",
                )
            yield Detail(id="detail", classes="panel")
        with Horizontal(id="keys"):
            with Horizontal(classes="-wide-only"):
                yield KeyHint("Tab", "Next panel", "app.focus_next")
            with Horizontal(classes="-narrow-only"):
                yield KeyHint("i", "Images", "toggle_images")
            yield Static(id="space")
            yield KeyHint("q", "Quit", "app.quit")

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
        settled = [action.engagement_id for action in self._actions.values() if action.reported]
        self._read(not self._ready, settled)

    def _reload_now(self) -> None:
        """For when something has changed: a read already under way may have missed it."""
        if self._reading:
            self._read_again = True
        else:
            self.reload()

    @work(thread=True)
    def _read(self, with_foreign: bool, settled: list[str]) -> None:
        try:
            rows = [
                _Row(status, _short_path(paths.workspace_dir(status.id)))
                for status in engagements.list_all()
            ]
            foreign = []
            if with_foreign:
                foreign = engagements.foreign_dirs()
            self.post_message(self.Loaded(rows, images.list_all(), foreign, settled))
        except HdockError as error:
            self.post_message(self.Failed(error, settled))

    @on(Loaded)
    def _loaded(self, event: Loaded) -> None:
        self._ready = True
        self._last_error = None
        self._rows = {row.status.id: row for row in event.rows}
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

    def _read_ended(self, settled: list[str]) -> None:
        self._reading = False
        for engagement_id in settled:
            del self._actions[engagement_id]
        self._show_engagements()
        if self._read_again:
            self._read_again = False
            self.reload()

    def _show_engagements(self) -> None:
        self.query_one("#engagements-panel", ListPanel).fill(
            [
                _engagement_cells(row.status, self._busy(engagement_id))
                for engagement_id, row in self._rows.items()
            ]
        )
        self._update_detail()

    def _busy(self, engagement_id: str) -> str | None:
        """What is being done with that engagement, such as `stopping…`."""
        action = self._actions.get(engagement_id)
        if action is None:
            return None
        return action.name + "…"

    def _show_error(self, message: str, exit_code: int | None = None) -> None:
        """With `exit_code`, closing the dialog closes the TUI too."""

        def closed(_: None) -> None:
            if exit_code is not None:
                self.app.exit(return_code=exit_code)
            else:
                self._reload_now()

        self.app.push_screen(ErrorScreen(message), closed)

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
        detail.show_state(row.status.state, action)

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
        # By now another one may be selected.
        if event.row == self._detailed:
            self.query_one(Detail).show_usage(event.workspace)

    # Actions ----------------------------------------------------------------

    def _target(self, action: str) -> str | None:
        """The selected engagement, if that action can be used on it now."""
        row = self._selected()
        if row is None or row.status.id in self._actions:
            return None
        if all(action != allowed for _, _, allowed in ACTIONS[row.status.state]):
            return None
        return row.status.id

    def action_start(self) -> None:
        engagement_id = self._target("start")
        if engagement_id is not None:
            self._begin(
                _Action(
                    engagement_id, "starting", "running", "was already running", engagements.start
                )
            )

    def action_stop(self) -> None:
        engagement_id = self._target("stop")
        if engagement_id is not None:
            self._begin(
                _Action(
                    engagement_id, "stopping", "stopped", "was already stopped", engagements.stop
                )
            )

    def _begin(self, action: _Action) -> None:
        self._actions[action.engagement_id] = action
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

    @on(Ended)
    def _action_ended(self, event: Ended) -> None:
        action = event.action
        action.reported = True
        if action.error is not None:
            self._show_error(str(action.error))
            return
        text = action.unchanged
        if action.result.changed:
            text = action.done
        self.notify("{}: {}".format(action.engagement_id, text), markup=False)
        if action.result.warning is not None:
            self._warn(action.result.warning)
        self._reload_now()

    async def finish_actions(self) -> None:
        """With the interface already closed, waits for what is under way and says how it ends.

        Raises `HdockError` if any action fails.
        """
        errors = []
        for action in self._actions.values():
            if action.reported:
                continue
            if not action.ended.is_set():
                _write("Finishing: {} {}…".format(action.name, action.engagement_id))
            while not action.ended.is_set():
                # Without blocking, so that Ctrl+C still works.
                await asyncio.sleep(0.05)
            if action.error is not None:
                errors.append(str(action.error))
            elif action.result.warning is not None:
                _write("Warning: " + action.result.warning)
        if errors:
            raise HdockError("\n".join(errors))

    def action_shell(self) -> None:
        """Lends the terminal to the shell. It blocks the TUI, not the threads."""
        engagement_id = self._target("shell")
        if engagement_id is None:
            return
        running = True
        problem = None
        with self.app.suspend():
            # asyncio takes Ctrl+C to close the application. Here it only interrupts the shell.
            handler = signal.getsignal(signal.SIGINT)
            try:
                signal.signal(signal.SIGINT, signal.default_int_handler)
                running = engagements.open_shell(
                    engagement_id,
                    os.environ.get("TERM", ""),
                    os.environ.get("COLORTERM", ""),
                    lambda: _write("{}: running".format(engagement_id)),
                )
            except HdockError as error:
                problem = str(error)
            except KeyboardInterrupt:
                problem = "The shell of {} was interrupted with Ctrl+C.".format(engagement_id)
            except Exception as error:
                problem = str(_unexpected(error))
            finally:
                signal.signal(signal.SIGINT, handler)
        if problem is not None:
            self._show_error(problem)
            return
        if not running:
            self._warn(
                "{}: the session was cut off: the container is no longer running.".format(
                    engagement_id
                )
            )
        self._reload_now()

    def _warn(self, message: str) -> None:
        self.notify(message, severity="warning", markup=False)

    # Keys -------------------------------------------------------------------

    def action_toggle_images(self) -> None:
        """Swaps the lists, when there is no room for both."""
        if not self.has_class("-narrow"):
            return
        self.toggle_class("-images")
        shown = "#engagements"
        if self.has_class("-images"):
            shown = "#images"
        self.query_one(shown, Table).focus()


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
    built_at = image.built_at.astimezone(now.tzinfo)
    built = ago(now - built_at)
    if built_at.date() == now.date():
        built = "today " + built_at.strftime("%H:%M")
    style = "$muted"
    if images.is_outdated(image):
        style = "$warning"
    return (
        (image.tag, ""),
        (modes_text(image.modes), "$muted"),
        (built, style),
        (image_size(image), "$muted"),
    )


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


def _now() -> datetime:
    """Local time with its time zone."""
    return datetime.now().astimezone()
