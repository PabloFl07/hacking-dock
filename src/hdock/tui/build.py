"""The build of an image: its state, its thread and the panel that shows it."""

import threading
import time
from collections import deque
from dataclasses import dataclass, field

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.content import Content
from textual.widgets import RichLog, Static

from hdock.core import images
from hdock.core.errors import HdockError
from hdock.core.images import Image
from hdock.tui.widgets import KeyHint

# The names that `images.build` passes to `on_step`, in order. `core` only announces the one that
# starts: they are here to show the pending ones, and a test compares them with the Containerfile.
STEPS = (
    "Downloading Kali",
    "Installing packages",
    "Removing capabilities from binaries",
    "Installing Powerlevel10k",
    "Configuring the shell",
)
# Of output. The oldest ones are lost.
_MAX_LINES = 5000
# The rest waits for the next time: after a long shell, all of them would freeze the screen.
_LINES_AT_ONCE = 500
_NOTE = "You can keep working. The image appears in the list only if every step succeeds."
_CANCELLING_NOTE = "Cancelling. It stops at Podman's next line of output, which can take a while."


class _CancelledError(Exception):
    """Raised inside `on_line`, which is how `core` learns that it has to stop Podman."""


@dataclass
class Build:
    """State of a build, shared by its thread, which writes, and the screen, which reads.

    The thread never waits for the screen. If it did, the build would stall while a shell is
    open, because Textual is suspended during that time.
    """

    modes: list[str]
    lines: deque[str] = field(default_factory=lambda: deque(maxlen=_MAX_LINES))
    # Name of each step that has started, and when.
    steps: list[tuple[str, float]] = field(default_factory=list)
    started_at: float = field(default_factory=time.monotonic)
    ended_at: float = 0.0
    # How it ended: with an image, with an error or, without either, cancelled.
    image: Image | None = None
    error: HdockError | None = None
    cancelled: bool = False
    ended: threading.Event = field(default_factory=threading.Event)
    # Whether the user has already been told how it ended.
    reported: bool = False

    def start(self) -> None:
        # Not a Textual worker: on quitting, it cancels those whose thread has not started yet.
        threading.Thread(target=self._run).start()

    def cancel(self) -> None:
        """It takes effect at the next line of output. If there are no more, the image is built."""
        self.cancelled = True

    def _run(self) -> None:
        try:
            self.image = images.build(self.modes, self._on_line, on_step=self._on_step)
        except _CancelledError:
            pass
        except HdockError as error:
            self.error = error
        except Exception as error:
            self.error = HdockError("Unexpected error: {!r}".format(error))
        finally:
            self.ended_at = time.monotonic()
            self.ended.set()

    def _on_step(self, name: str) -> None:
        self._check()
        self.steps.append((name, time.monotonic()))

    def _on_line(self, line: str) -> None:
        self._check()
        self.lines.append(line)

    def _check(self) -> None:
        if self.cancelled:
            raise _CancelledError

    def now(self) -> float:
        """The present or, if it has ended, when it did."""
        if self.ended.is_set():
            return self.ended_at
        return time.monotonic()


class BuildPanel(Horizontal):
    """Folded, one line with the current step. Unfolded, all of them and Podman's output.

    `-output` on the screen unfolds it: the panels around it change too.
    """

    def __init__(self) -> None:
        super().__init__(id="build", classes="panel")
        # What each text shows, to touch only what changes, and whether the error is written.
        self._shown: dict[str, str] = {}
        self._error_written = False
        self._cancel_hints = [
            KeyHint("c", "Cancel", "cancel_build"),
            KeyHint("c", "Cancel the build", "cancel_build"),
        ]

    def compose(self) -> ComposeResult:
        yield Static(id="summary")
        with Horizontal(id="toggle"):
            yield KeyHint("l", "Show output", "toggle_output")
            yield self._cancel_hints[0]
        with Vertical(id="steps"):
            yield Static(id="step-list")
            yield Static(id="note")
            yield KeyHint("l", "Hide output", "toggle_output")
            yield self._cancel_hints[1]
        yield RichLog(id="output", wrap=False, max_lines=_MAX_LINES)

    def clear(self) -> None:
        self._error_written = False
        self.query_one(RichLog).clear()

    def show(self, build: Build) -> None:
        # Read once: the thread may end it halfway through.
        ended = build.ended.is_set()
        self._show_output(build, ended)
        self._show_texts(build, ended)
        self._change("#step-list", _steps_text(build, ended))
        note = _NOTE
        if build.cancelled:
            note = _CANCELLING_NOTE
        self._change("#note", Content(note))
        # With a class: an inline style would also show the note where the TCSS hides it.
        self.set_class(ended, "-ended")
        for hint in self._cancel_hints:
            hint.display = not ended and not build.cancelled

    def _change(self, selector: str, content: Content) -> None:
        if self._shown.get(selector) != content.markup:
            self._shown[selector] = content.markup
            self.query_one(selector, Static).update(content)

    def _show_output(self, build: Build, ended: bool) -> None:
        output = self.query_one(RichLog)
        width = output.scrollable_content_region.width
        # Folded it has no width, so the lines wait for it.
        if not self.screen.has_class("-output") or width == 0:
            return
        for _ in range(min(len(build.lines), _LINES_AT_ONCE)):
            output.write(Text.from_ansi(build.lines.popleft()))
        if build.lines or not ended:
            return
        if build.error is not None and not self._error_written:
            self._error_written = True
            # The output is cut at the edge, but the error has to be read whole.
            error = Text(str(build.error), style="bold")
            for line in error.wrap(self.app.console, width):
                output.write(line)

    def _show_texts(self, build: Build, ended: bool) -> None:
        spent = elapsed_text(build.now() - build.started_at)
        modes = ",".join(build.modes)
        cause = ""
        if not ended:
            title = "Building {}, {}, step {} of {}".format(
                modes, spent, max(len(build.steps), 1), len(build.steps) + len(_pending(build))
            )
            now = "Starting"
            if build.steps:
                now = build.steps[-1][0]
            summary = [("Now", "bold $accent"), " " + now]
            if build.cancelled:
                title = "Cancelling the build of {}, {}".format(modes, spent)
                summary = [("Cancelling…", "bold $warning"), " " + now]
        elif build.image is not None:
            title = "Built {} in {}".format(build.image.tag, spent)
            summary = [("Done", "bold $success"), " {} in {}".format(build.image.tag, spent)]
        elif build.error is not None:
            title = "Failed after " + spent
            cause = str(build.error).partition("\n")[0]
            summary = [("Failed", "bold $error"), " after {}: {}".format(spent, cause)]
        else:
            title = "Cancelled after " + spent
            summary = [("Cancelled", "bold $warning"), " after " + spent]

        self._change("#summary", Content.assemble(*summary))
        unfolded = self.screen.has_class("-output")
        if ended and not unfolded:
            title = "Last build"
        self.border_title = title
        # In a narrow terminal the unfolded panel only has room for the output.
        keys = ""
        if unfolded and self.screen.has_class("-narrow"):
            keys = "[bold $accent]l[/] Hide output"
            if not ended and not build.cancelled:
                keys += "   [bold $accent]c[/] Cancel"
        self.border_subtitle = keys


def elapsed_text(seconds: float) -> str:
    minutes, rest = divmod(int(seconds), 60)
    if minutes:
        return "{}m {}s".format(minutes, rest)
    return "{}s".format(rest)


def _pending(build: Build) -> list[str]:
    started = [name for name, _ in build.steps]
    return [name for name in STEPS if name not in started]


def _steps_text(build: Build, ended: bool) -> Content:
    """Never as markup: the names come out of the build."""
    lines = []
    last = len(build.steps) - 1
    for position, (name, start) in enumerate(build.steps):
        state = ("done  ", "bold $success")
        end = build.now()
        weight = ""
        if position < last:
            end = build.steps[position + 1][1]
        elif not ended:
            state = ("now   ", "bold $accent")
            weight = "bold"
        elif build.error is not None:
            state = ("fail  ", "bold $error")
        elif build.image is None:
            state = ("stop  ", "bold $warning")
        text = "{}{}".format(name.ljust(36), elapsed_text(end - start))
        lines.append(Content.assemble(state, (text, weight)))
    for name in _pending(build):
        lines.append(Content.assemble(("      " + name, "$dim")))
    return Content("\n").join(lines)
