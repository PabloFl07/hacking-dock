"""The scope of an engagement: seeing it, and accepting its changes."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.content import Content
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, Static

from hdock.core import readiness
from hdock.core.errors import HdockError, unexpected
from hdock.core.readiness import ScopeStatus
from hdock.core.scope_versions import Change
from hdock.text import change_heading, scope_lines
from hdock.tui.dialogs import LateScreen
from hdock.tui.widgets import KeyHint, is_closing

_SCROLL = (
    Binding("up", "scroll(-1)"),
    Binding("down", "scroll(1)"),
    Binding("pageup", "scroll(-10)"),
    Binding("pagedown", "scroll(10)"),
)
_LINE_STYLES = {"+": "$success", "-": "$error"}


def _differences(change: Change) -> Content:
    """The container can write to the file: its lines are never markup."""
    lines = []
    for line in change.lines:
        style = ""
        if change.before is not None:
            style = _LINE_STYLES.get(line[:1], "")
        lines.append(Content.styled(line, style))
    return Content("\n").join(lines)


class ScopeChangeScreen(ModalScreen[str | None]):
    """What changes in the scope, to accept it.

    Returns the reason, empty if there is no need to give one, or None if it is not accepted.
    `change` is None if the scope goes back to the version recorded last.
    """

    BINDINGS = [
        Binding("escape", "dismiss(None)"),
        Binding("left", "app.focus_previous"),
        Binding("right", "app.focus_next"),
        *_SCROLL,
    ]

    def __init__(
        self, title: str, change: Change | None, missing: str, accept: str, reject: str
    ) -> None:
        """`missing` is what an audit still needs, one thing per line."""
        super().__init__()
        self._title = title
        self._change = change
        self._missing = missing
        self._buttons = (accept, reject)
        self._needs_reason = change is not None and change.needs_reason

    def compose(self) -> ComposeResult:
        accept, reject = self._buttons
        heading = "This goes back to the version recorded last."
        if self._change is not None:
            heading = change_heading(self._change)
        with Container(id="scope-change", classes="dialog") as dialog:
            dialog.border_title = self._title
            yield Static(heading, classes="row", markup=False)
            with VerticalScroll(id="differences", classes="row", can_focus=False):
                if self._change is not None:
                    yield Static(_differences(self._change))
                if self._missing:
                    yield Static(
                        "\nThe audit will not start until this is complete:\n" + self._missing,
                        classes="-warning",
                        markup=False,
                    )
            if self._needs_reason:
                with Horizontal(classes="row"):
                    yield Label("Reason", classes="label")
                    yield Input(id="reason", placeholder="Why the scope changes, or who agreed")
            with Horizontal(classes="buttons"):
                yield Button(accept, id="accept", classes="-primary", disabled=self._needs_reason)
                yield Button(reject, id="reject")

    def action_scroll(self, lines: int) -> None:
        self.query_one("#differences").scroll_relative(y=lines, animate=False)

    def _reason(self) -> str:
        if not self._needs_reason:
            return ""
        return self.query_one("#reason", Input).value.strip()

    @on(Input.Changed)
    def _reason_changed(self) -> None:
        self.query_one("#accept", Button).disabled = not self._reason()

    @on(Input.Submitted)
    @on(Button.Pressed, "#accept")
    def _accept(self) -> None:
        reason = self._reason()
        if reason or not self._needs_reason:
            self.dismiss(reason)

    @on(Button.Pressed, "#reject")
    def _reject(self) -> None:
        self.dismiss(None)


class ScopeScreen(LateScreen[HdockError]):
    """What may be tested, whether it is valid and what is not recorded yet.

    `edit` opens the editor, asks what is needed and ends when everything is done. Returns the
    reason if the scope cannot be read.
    """

    BINDINGS = [
        Binding("escape", "dismiss(None)"),
        Binding("e", "edit"),
        Binding("k", "scroll(-1)"),
        Binding("j", "scroll(1)"),
        *_SCROLL,
    ]

    @dataclass
    class Loaded(Message):
        """`status` is None if it could not be read."""

        status: ScopeStatus | None
        error: HdockError | None

    def __init__(self, engagement_id: str, edit: Callable[[], Awaitable[None]]) -> None:
        super().__init__()
        self._engagement_id = engagement_id
        self._edit = edit
        self._editing = False

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="scope-view", classes="panel", can_focus=False) as panel:
            panel.border_title = "Scope of " + self._engagement_id
            with Vertical():
                yield Static(id="scope-problems", classes="-warning", markup=False)
                yield Static(id="scope-text", markup=False)
                yield Static(id="scope-change-heading", classes="-warning", markup=False)
                yield Static(id="scope-differences")
        with Horizontal(id="keys"):
            yield KeyHint("e", "Edit", "edit")
            yield Static(id="space")
            yield KeyHint("Esc", "Back", "dismiss(None)")

    def on_mount(self) -> None:
        self._read()

    def action_scroll(self, lines: int) -> None:
        self.query_one("#scope-view").scroll_relative(y=lines, animate=False)

    def action_edit(self) -> None:
        # Holding the key down would open one editor after another.
        if not self._editing:
            self._editing = True
            # On quitting, Textual cancels it, and the private copy is deleted.
            self.run_worker(self._edit_and_read())

    async def _edit_and_read(self) -> None:
        try:
            await self._edit()
        finally:
            self._editing = False
        self._read()

    @work(thread=True)
    def _read(self) -> None:
        status = None
        problem = None
        try:
            status = readiness.scope_status(self._engagement_id)
        except HdockError as error:
            problem = error
        except Exception as error:
            problem = unexpected(error)
        self.post_message(self.Loaded(status, problem))

    @on(Loaded)
    def _loaded(self, event: Loaded) -> None:
        # It may have been closed without waiting.
        if is_closing(self) or self not in self.app.screen_stack:
            return
        if event.error is not None:
            self.close_with(event.error)
        else:
            self._show(event.status)

    def _show(self, status: ScopeStatus) -> None:
        checked = status.checked
        problems = ""
        if checked.has_mistakes:
            problems = "The scope is not valid. Nothing can start until this is fixed:\n"
        elif checked.report.problems:
            problems = "The audit will not start until this is complete:\n"
        if problems:
            problems += checked.report.listing + "\n"
        for warning in checked.report.warnings:
            problems += "Warning: {}.\n".format(warning)
        text = ""
        if checked.scope is not None:
            text = "\n".join(scope_lines(checked.scope)) + "\n"
        heading = ""
        differences = Content("")
        if status.change is not None:
            heading = "This version is not recorded yet. It will be when the engagement starts."
            if status.change.needs_reason:
                heading = "Not recorded yet, and starting will ask you why it changes.\n"
                heading += change_heading(status.change)
                differences = _differences(status.change)
        for selector, content in (
            ("#scope-problems", problems),
            ("#scope-text", text),
            ("#scope-change-heading", heading),
            ("#scope-differences", differences),
        ):
            part = self.query_one(selector, Static)
            part.update(content)
            part.display = bool(content)
