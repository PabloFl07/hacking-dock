"""The TUI with a simulated `core`: what is shown and when it is read again."""

import asyncio
import queue
import re
import signal
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from textual.command import CommandList
from textual.widgets import DataTable

import hdock.tui
from hdock.constants import STEP_MARKER
from hdock.core import clock, creation, engagements, images, inventory, tools, workspaces
from hdock.core.engagements import ActionResult, ShellResult
from hdock.core.errors import HdockError, HostError, JournalError, PodmanError
from hdock.core.images import Image
from hdock.core.inventory import EngagementStatus, ForeignDir, State
from hdock.core.metadata import Engagement
from hdock.core.readiness import UnrecordedScopeError
from hdock.core.scope_versions import Change
from hdock.core.workspaces import Archive, Workspace
from hdock.tui import build as build_module
from hdock.tui import main_screen
from hdock.tui import terminal as terminal_module
from hdock.tui.app import HdockApp
from hdock.tui.build import STEPS
from hdock.tui.delete_dialogs import ArchivedScreen, DeleteScreen
from hdock.tui.dialogs import ErrorScreen
from hdock.tui.main_screen import MainScreen
from hdock.tui.new_dialogs import BuildScreen, NewScreen

WIDE = (120, 34)
NARROW = (80, 24)
NOW = datetime.fromisoformat("2026-12-24T16:45:00+01:00")


def engagement(engagement_id, state=State.STOPPED, description="Web practice", warning=None):
    created_at = datetime.fromisoformat("2026-12-23T18:44:00+01:00")
    if state == State.NO_WORKSPACE:
        return EngagementStatus(engagement_id, state, (), None, None, warning)
    data = Engagement(
        id=engagement_id,
        description=description,
        created_at=created_at,
        image_tag="hdock:light-2026.12.23",
        image_id="sha256:1",
        modes=("light",),
        base_digest="sha256:2",
        image_built_at=created_at,
    )
    return EngagementStatus(engagement_id, state, ("light",), data, created_at, warning)


def built(tag, built_at):
    return Image(
        "hdock:" + tag, "sha256:1", ("light",), "", datetime.fromisoformat(built_at), 684_000_000
    )


class FakeCore:
    """What `core` returns. `error` is what it raises instead, if there is one."""

    def __init__(self):
        self.statuses = [engagement("lab-demo", State.RUNNING), engagement("lab-web")]
        self.images = [built("new", "2026-12-24T09:48:00+01:00")]
        self.foreign = []
        self.error = None
        self.reads = 0
        self.measured = []
        # Actions received, and what they raise or return.
        self.calls = []
        self.action_error = None
        self.result = ActionResult(changed=True)
        # What `check_deletable` raises, and what the zip lacks.
        self.check_error = None
        self.skipped = ()
        self.renamed = ()
        # Function that runs in place of the shell.
        self.shell = lambda: True
        # What it warns about once the shell is closed.
        self.shell_warning = None
        # What starting the container gave before the shell.
        self.ready = ActionResult(changed=False)

    def list_engagements(self):
        self.reads += 1
        if self.error is not None:
            raise self.error
        return list(self.statuses)

    def start(self, engagement_id):
        return self._act("start", engagement_id, State.RUNNING)

    def stop(self, engagement_id):
        return self._act("stop", engagement_id, State.STOPPED)

    def create(self, engagement_id, image, description):
        self.calls.append(("create", engagement_id, image.tag, description))
        if self.action_error is not None:
            raise self.action_error
        self.statuses.append(engagement(engagement_id, description=description))
        self.statuses.sort(key=lambda status: status.id)

    def archive(self, engagement_id):
        self._act("archive", engagement_id, None)
        return Archive(
            Path("/zips") / (engagement_id + ".zip"), "9f" * 32, self.skipped, self.renamed
        )

    def check_deletable(self, engagement_id):
        if self.check_error is not None:
            raise self.check_error
        for status in self.statuses:
            if status.id == engagement_id:
                return Workspace(
                    engagement_id,
                    Path("/w"),
                    status.state,
                    timedelta(days=3),
                    timedelta(hours=1),
                    23,
                    4_100_000,
                )
        return None

    def delete(self, engagement_id):
        self._act("delete", engagement_id, None)
        self.statuses = [status for status in self.statuses if status.id != engagement_id]

    def remove_container(self, engagement_id):
        return self._act("remove_container", engagement_id, State.NO_CONTAINER)

    def open_shell(self, engagement_id, terminal, color_support, on_ready):
        on_ready(self.ready)
        self.calls.append(("shell", engagement_id, terminal, color_support))
        running = self.shell()
        self._change(engagement_id, State.RUNNING)
        return ShellResult(running, self.shell_warning)

    def _act(self, name, engagement_id, state):
        self.calls.append((name, engagement_id))
        if self.action_error is not None:
            raise self.action_error
        if state is not None:
            self._change(engagement_id, state)
        return self.result

    def _change(self, engagement_id, state):
        for position, status in enumerate(self.statuses):
            if status.id == engagement_id:
                self.statuses[position] = replace(status, state=state)

    def describe(self, status):
        self.measured.append(status.id)
        idle = timedelta(hours=20)
        return Workspace(status.id, Path("/w"), status.state, None, idle, 11, 1_200_000)


@contextmanager
def _suspended():
    yield


@pytest.fixture
def core(monkeypatch):
    fake = FakeCore()
    monkeypatch.setattr(inventory, "list_all", fake.list_engagements)
    monkeypatch.setattr(inventory, "foreign_dirs", lambda: list(fake.foreign))
    monkeypatch.setattr(images, "list_all", lambda: list(fake.images))
    monkeypatch.setattr(workspaces, "describe", lambda status: fake.describe(status))
    monkeypatch.setattr(creation, "create", fake.create)
    for name in ("start", "stop", "open_shell", "remove_container"):
        monkeypatch.setattr(engagements, name, getattr(fake, name))
    for name in ("archive", "check_deletable", "delete"):
        monkeypatch.setattr(workspaces, name, getattr(fake, name))
    # Without a terminal, Textual cannot lend it.
    monkeypatch.setattr(HdockApp, "suspend", lambda self: _suspended())
    monkeypatch.setattr(clock, "now", lambda: NOW)
    # The tests refresh by hand.
    monkeypatch.setattr(main_screen, "REFRESH_SECONDS", 3600)
    return fake


class FakeBuilder:
    """In place of `images.build`: it goes on as the test says, and stops as `core` does."""

    def __init__(self, core):
        self._core = core
        self._orders = queue.Queue()
        self.modes = []
        # Whether the callback stopped it.
        self.stopped = False

    def step(self, name):
        self._orders.put(("step", name))

    def line(self, text):
        self._orders.put(("line", text))

    def end(self, error=None):
        self._orders.put(("end", error))

    def build(self, modes, on_line, base_digest=None, use_cache=False, on_step=None):
        assert not use_cache
        self.modes.append(modes)
        while True:
            order, value = self._orders.get(timeout=20)
            if order == "end":
                if value is not None:
                    raise value
                image = built("light-2026.12.24", "2026-12-24T16:40:00+01:00")
                self._core.images = [image, *self._core.images]
                return image
            try:
                {"step": on_step, "line": on_line}[order](value)
            except Exception:
                self.stopped = True
                raise


@pytest.fixture
def builder(core, monkeypatch):
    fake = FakeBuilder(core)
    monkeypatch.setattr(images, "build", fake.build)
    monkeypatch.setattr(build_module, "REFRESH_SECONDS", 0.05)
    yield fake
    # So that no thread is left waiting.
    fake.end()


class Terminal:
    """The running TUI, as the user sees it."""

    def __init__(self, app, pilot):
        self.app = app
        self.pilot = pilot

    async def settle(self):
        # Reading the data may start a measurement.
        for _ in range(2):
            await self.until(lambda: not self.main._actions.untold)
            await self.app.workers.wait_for_complete()
            await self.pilot.pause()

    async def press(self, *keys):
        await self.pilot.press(*keys)
        await self.settle()

    async def type(self, text):
        """At once: long texts take several seconds key by key."""
        self.app.focused.insert_text_at_cursor(text)
        await self.settle()

    async def until(self, condition):
        """Waits without `settle`, for when there is a thread that does not end yet."""
        async with asyncio.timeout(10):
            while not condition():
                await self.pilot.pause(0.01)

    async def shows(self, text):
        await self.until(lambda: text in self.text)

    async def refresh(self):
        self.main.reload()
        await self.settle()

    @property
    def main(self):
        return self.app.screen_stack[1]

    @property
    def selected(self):
        return self.main.query_one("#engagements", DataTable).selected

    @property
    def text(self):
        strips = self.app.screen._compositor.render_strips()
        return "\n".join("".join(segment.text for segment in strip) for strip in strips)


def use(scenario, size=WIDE):
    """Opens the TUI, runs the scenario and returns the application, already closed."""

    async def run():
        app = HdockApp()
        async with app.run_test(size=size, notifications=True) as pilot:
            terminal = Terminal(app, pilot)
            await terminal.settle()
            await scenario(terminal)
        return app

    return asyncio.run(run())


@pytest.mark.parametrize(
    ("size", "visible", "hidden"),
    [
        ((120, 34), ["─ Engagements", "─ Images", "Next panel", "11, 1.2 MB"], ["i Images"]),
        ((153, 34), ["─ Engagements", "─ Images", "Next panel", "11, 1.2 MB"], ["i Images"]),
        ((120, 29), ["─ Engagements", "11, 1.2 MB"], ["─ Images"]),
        ((80, 24), ["─ Engagements", "i Images"], ["─ Images", "Next panel", "Files"]),
    ],
)
def test_main_screen_fits_the_terminal(core, size, visible, hidden):
    """Each size shows its panels, and everything in them is whole.

    Case: at 80x24 a panel pushes the key bar off the screen, or a column is cut.
    Affects: tui.main_screen, tui.tables, tui.detail, hdock.tcss
    How: two engagements and an image, in the sizes where the layout changes.
    """

    async def scenario(terminal):
        text = terminal.text
        for expected in [
            "running",
            "2026-12-23 18:44",
            "Web practice",
            "hdock:light-2026.12.23",
            "~/.local/share/hdock/workspaces/lab-demo",
            *visible,
        ]:
            assert expected in text
        for unexpected in hidden:
            assert unexpected not in text
        assert text.splitlines()[-1].rstrip().endswith("q Quit")

    use(scenario, size)


def test_missing_data_is_named(core):
    """What is not known has a text, and core's warning explains why.

    Case: an engagement without a workspace breaks the screen or shows None.
    Affects: tui.detail, tui.tables
    How: only a container is left; its workspace must not be measured.
    """
    core.statuses = [engagement("old-lab", State.NO_WORKSPACE, warning="Its files are gone.")]

    async def scenario(terminal):
        row = terminal.text.splitlines()[2]
        assert re.search(r"old-lab +no workspace +- +unknown", row)
        assert re.search(r"Files +unknown", terminal.text)
        assert "Its files are gone." in terminal.text
        assert core.measured == []

    use(scenario)


@pytest.mark.parametrize(
    ("built_at", "expected"),
    [
        ("2026-12-24T00:05:00+01:00", "today 00:05"),
        ("2026-12-23T23:55:00+01:00", "16 hours ago"),
        ("2026-12-14T10:00:00+01:00", "10 days ago"),
        # The same instant as 00:30 of today, in the time zone of the machine.
        ("2026-12-23T23:30:00+00:00", "today 00:30"),
    ],
)
def test_build_date_of_an_image_is_relative(core, built_at, expected):
    """The time is shown only for the images built today.

    Case: yesterday's image says "today", and an engagement starts with old packages.
    Affects: tui.widgets.built_text, tui.tables.ImagesPanel
    How: images around midnight, one of them in another time zone, at a fixed time.
    """
    core.images = [built("light", built_at)]

    async def scenario(terminal):
        assert expected in terminal.text

    use(scenario)


def test_empty_lists_say_so(core):
    """With nothing to show, each panel says it.

    Case: on first use the screen is blank and seems to be still loading.
    Affects: tui.tables.ListPanel
    How: without engagements or images, and then with one engagement.
    """
    core.statuses, statuses = [], core.statuses
    core.images = []

    async def scenario(terminal):
        assert "There are no engagements." in terminal.text
        assert "There are no images." in terminal.text
        core.statuses = statuses
        await terminal.refresh()
        assert "There are no engagements." not in terminal.text
        assert terminal.selected == "lab-demo"

    use(scenario)


def test_data_is_not_markup(core):
    """A description with markup is shown as it was written.

    Case: a program in the container edits engagement.yaml and changes or breaks the screen.
    Affects: tui.detail.Detail
    How: a description with a valid tag and a warning with one that is not closed.
    """
    core.statuses = [engagement("lab-web", description="[bold]x[/]", warning="[red] damaged [/b]")]

    async def scenario(terminal):
        assert "[bold]x[/]" in terminal.text
        assert "[red] damaged [/b]" in terminal.text

    use(scenario)


def test_refresh_keeps_the_selected_engagement(core):
    """A refresh keeps the same engagement selected, even if its position changes.

    Case: another one appears above, and the next key acts on the wrong engagement.
    Affects: tui.tables.Table.fill
    How: lab-web is selected and a new one comes before it.
    """

    async def scenario(terminal):
        await terminal.press("j")
        assert terminal.selected == "lab-web"
        core.statuses.insert(0, engagement("dns-lab"))
        await terminal.refresh()
        assert terminal.selected == "lab-web"
        assert "─ lab-web" in terminal.text

    use(scenario)


def test_refresh_after_the_selected_engagement_is_gone(core):
    """If the selected engagement disappears, another one is selected and its detail shown.

    Case: `hdock rm` in another terminal leaves the TUI with the detail of what is gone.
    Affects: tui.tables.Table.fill, tui.main_screen
    How: the last one is selected and deleted, and then the other one too.
    """

    async def scenario(terminal):
        await terminal.press("j")
        core.statuses.pop()
        await terminal.refresh()
        assert terminal.selected == "lab-demo"
        assert "─ lab-demo" in terminal.text
        core.statuses.pop()
        await terminal.refresh()
        assert terminal.selected is None
        assert "Workspace" not in terminal.text

    use(scenario)


def test_refresh_without_changes_does_not_measure_again(core):
    """The files are measured again only if the engagement changes.

    Case: every five seconds the TUI walks a workspace with thousands of files.
    Affects: tui.detail.Detail.show
    How: a refresh with the same data, and another one with a new state.
    """

    async def scenario(terminal):
        await terminal.refresh()
        assert core.measured == ["lab-demo"]
        core.statuses[0] = engagement("lab-demo", State.STOPPED)
        await terminal.refresh()
        assert core.measured == ["lab-demo", "lab-demo"]
        assert "running" not in terminal.text

    use(scenario)


@pytest.mark.parametrize("error", [None, HdockError("It was cut off.")])
def test_files_are_measured_again_after_the_shell(core, error):
    """On coming back from a shell, the files are counted again.

    Case: five captures are saved, and the detail goes on showing the figures from before.
    Affects: tui.flows.Flows.open_shell, tui.detail.Detail.forget
    How: a shell in a running engagement, which stays the same; it ends well and with an error.
    """

    def shell():
        if error is not None:
            raise error
        return True

    core.shell = shell

    async def scenario(terminal):
        assert core.measured == ["lab-demo"]
        await terminal.press("enter")
        if error is not None:
            await terminal.press("escape")
        assert core.measured == ["lab-demo", "lab-demo"]
        assert "11, 1.2 MB" in terminal.text

    use(scenario)


def test_unexpected_error_while_reading_does_not_close_the_tui(core):
    """An error nobody foresaw is shown, and the last data stays.

    Case: a strange file in a workspace closes the TUI with a traceback.
    Affects: tui.main_screen.MainScreen
    How: reading the list raises a KeyError after having worked once.
    """

    async def scenario(terminal):
        core.error = KeyError("potato")
        await terminal.refresh()
        assert isinstance(terminal.app.screen, ErrorScreen)
        assert "potato" in terminal.text
        await terminal.press("escape")
        assert "lab-web" in terminal.text

    use(scenario)


def test_slow_measurement_goes_to_its_engagement(core):
    """While an engagement is measured, another can be selected, and the results do not mix.

    Case: the size of a large workspace appears in the detail of another engagement.
    Affects: tui.detail.Detail
    How: lab-demo is not measured until lab-web has been selected and measured.
    """
    release = threading.Event()
    describe = core.describe

    def slow(status):
        workspace = describe(status)
        if status.id == "lab-demo":
            release.wait(10)
            return Workspace(status.id, Path("/w"), status.state, None, timedelta(), 999, 0)
        return workspace

    core.describe = slow

    async def run():
        app = HdockApp()
        async with app.run_test(size=WIDE) as pilot:
            terminal = Terminal(app, pilot)
            while core.measured != ["lab-demo"]:
                await pilot.pause(0.01)
            await pilot.pause()
            assert re.search(r"Files +…", terminal.text)
            await pilot.press("j")
            while "11, 1.2 MB" not in terminal.text:
                await pilot.pause(0.01)
            release.set()
            await terminal.settle()
            assert "11, 1.2 MB" in terminal.text
            assert "999" not in terminal.text

    try:
        asyncio.run(asyncio.wait_for(run(), 10))
    finally:
        release.set()


def test_workspace_deleted_while_measuring(core):
    """If the workspace disappears while it is measured, the TUI goes on.

    Case: `hdock rm --data` in another terminal closes the TUI with a traceback.
    Affects: tui.detail.Detail
    How: measuring raises the error of a directory that does not exist.
    """

    def missing(status):
        raise FileNotFoundError(2, "No such file or directory")

    core.describe = missing

    async def scenario(terminal):
        assert re.search(r"Files +unknown", terminal.text)

    use(scenario)


def test_data_is_refreshed_on_its_own(core, monkeypatch):
    """The changes made outside the TUI appear without touching anything.

    Case: a container stopped from another terminal is shown as running forever.
    Affects: tui.main_screen
    How: a very short interval, and an engagement that appears after starting.
    """
    monkeypatch.setattr(main_screen, "REFRESH_SECONDS", 0.02)

    async def scenario(terminal):
        core.statuses.append(engagement("new-lab"))
        while "new-lab" not in terminal.text:
            await terminal.pilot.pause(0.01)

    async def limited(terminal):
        await asyncio.wait_for(scenario(terminal), 10)

    use(limited)


def test_failed_refresh_is_shown_once(core):
    """An error shows its whole message, once, and the last data stays.

    Case: with Podman failing, the dialog opens again every five seconds.
    Affects: tui.main_screen, tui.dialogs.ErrorScreen
    How: the same failure twice, a refresh that works and the failure again.
    """
    failure = PodmanError("Podman failed\n[red]with[/] these commands:\n  chmod -R u+rwX /w")

    async def scenario(terminal):
        core.error = failure
        await terminal.refresh()
        assert isinstance(terminal.app.screen, ErrorScreen)
        for line in str(failure).splitlines():
            assert line in terminal.text
        await terminal.press("escape")
        await terminal.refresh()
        assert terminal.app.screen is terminal.main
        assert "lab-web" in terminal.text

        core.error = None
        await terminal.refresh()
        core.error = failure
        await terminal.refresh()
        assert isinstance(terminal.app.screen, ErrorScreen)

    use(scenario)


def test_error_longer_than_the_terminal_can_be_read_whole(core):
    """The arrows move an error that does not fit.

    Case: an audit without its data lists more problems than lines, and the last ones are never
        seen without a mouse.
    Affects: tui.dialogs.ErrorScreen
    How: an error of thirty lines at 80x24, and the down and up arrows.
    """
    core.action_error = HdockError("\n".join("problem {}.".format(n) for n in range(1, 31)))

    async def scenario(terminal):
        terminal.main.query_one("#engagements").select("lab-web")
        await terminal.press("s")
        assert "problem 1." in terminal.text
        assert "problem 30." not in terminal.text
        await terminal.press(*["down"] * 20)
        assert "problem 30." in terminal.text
        assert "Close" in terminal.text
        await terminal.press(*["up"] * 20)
        assert "problem 1." in terminal.text

    use(scenario, NARROW)


@pytest.mark.parametrize("key", ["s", "enter"])
def test_unrecorded_scope_says_what_to_run(core, key):
    """If the scope is not recorded, the TUI shows whole the command that records it.

    Case: the command is cut off at 80x24, and there is no way to go on from the TUI.
    Affects: core.readiness.UnrecordedScopeError, tui.dialogs.ErrorScreen
    How: the longest identifier, on starting and on opening a shell.
    """
    change = Change(None, "0" * 64, None, b"", needs_reason=True)
    error = UnrecordedScopeError("a" * 40, change)

    def fail():
        raise error

    core.action_error = error
    core.shell = fail

    async def scenario(terminal):
        terminal.main.query_one("#engagements").select("lab-web")
        await terminal.press(key)
        assert isinstance(terminal.app.screen, ErrorScreen)
        text = " ".join(terminal.text.replace("│", " ").split())
        assert 'hdock scope {} --reason "…"'.format("a" * 40) in text
        assert "Close" in text

    use(scenario, NARROW)


def test_shell_warns_before_opening(core, monkeypatch):
    """What `core` warns about is written before the shell takes the terminal.

    Case: working outside the agreed dates from the TUI, without knowing it.
    Affects: tui.terminal.open_shell
    How: a stopped engagement whose start comes with a warning.
    """
    core.ready = ActionResult(changed=True, warning="lab-web: it does not begin until 2027-01-11.")
    written = []
    before = []
    monkeypatch.setattr(terminal_module, "write", written.append)

    def shell():
        before.extend(written)
        return True

    core.shell = shell

    async def scenario(terminal):
        terminal.main.query_one("#engagements").select("lab-web")
        await terminal.press("enter")

    use(scenario)
    assert before == [
        "lab-web: running",
        "Warning: lab-web: it does not begin until 2027-01-11.",
    ]


def test_long_error_fits_the_smallest_terminal(core):
    """The dialog of a very long error keeps its button on the screen.

    Case: the output of Podman takes the whole screen and there is no visible way out.
    Affects: tui.dialogs.ErrorScreen, hdock.tcss
    How: an error of 60 lines at 80x24.
    """

    async def scenario(terminal):
        core.error = HdockError("\n".join(["line"] * 60))
        await terminal.refresh()
        assert "Close" in terminal.text
        assert "─ Error" in terminal.text

    use(scenario, NARROW)


def test_nothing_is_read_under_a_dialog(core):
    """There are no refreshes while a dialog is open.

    Case: the data changes under a dialog, and it no longer talks about what is selected.
    Affects: tui.main_screen
    How: a refresh with the error dialog open.
    """

    async def scenario(terminal):
        core.error = HdockError("reason")
        await terminal.refresh()
        reads = core.reads
        await terminal.refresh()
        assert core.reads == reads

    use(scenario)


def test_unprepared_host_closes_the_tui(core):
    """If the host is not ready on starting, the TUI says why and closes with its code.

    Case: without Podman installed, an empty screen stays open without explaining anything.
    Affects: tui.main_screen
    How: the first read fails with HostError, and the dialog is closed.
    """
    core.error = HostError("Cannot run the program: podman")

    async def scenario(terminal):
        assert str(core.error) in terminal.text
        await terminal.pilot.press("enter")

    assert use(scenario).return_code == 3


def test_other_errors_do_not_close_the_tui(core):
    """An error that can be fixed leaves the TUI open, even on starting.

    Case: a mistake in config.toml closes the TUI, and it has to be opened again to try.
    Affects: tui.main_screen
    How: the first read fails, the dialog is closed and the next read works.
    """
    core.error = HdockError("Unknown key in config.toml")

    async def scenario(terminal):
        await terminal.press("enter")
        # Nothing has been read: it is not known whether there are any.
        assert "There are no engagements." not in terminal.text
        core.error = None
        await terminal.refresh()
        assert "lab-web" in terminal.text

    use(scenario)


def test_foreign_dirs_are_announced_once(core):
    """The directories that are not hdock's are announced on starting, and not again.

    Case: the same notification comes back every five seconds, or a name breaks it.
    Affects: tui.main_screen
    How: a directory with markup in its name, and a second refresh.
    """
    core.foreign = [ForeignDir(Path("/w/[red]backup"), "it has no marker")]

    async def scenario(terminal):
        assert "[red]backup is not an hdock workspace" in terminal.text
        await terminal.refresh()
        assert len(terminal.app._notifications) == 1

    use(scenario)


def test_images_replace_the_engagements_when_narrow(core):
    """In a narrow terminal, `i` swaps the lists, and the focus follows.

    Case: the keys move the selection of a list that is not shown.
    Affects: tui.main_screen, hdock.tcss
    How: `i` twice at 80x24; at 120x34, where both fit, it does nothing.
    """

    async def narrow(terminal):
        await terminal.press("i")
        assert "─ Images" in terminal.text
        assert "─ Engagements" not in terminal.text
        assert terminal.app.focused.id == "images"
        await terminal.press("i")
        assert "─ Engagements" in terminal.text
        assert terminal.app.focused.id == "engagements"

    async def wide(terminal):
        await terminal.press("i")
        assert not terminal.main.has_class("-images")
        assert terminal.app.focused.id == "engagements"

    use(narrow, NARROW)
    use(wide)


def test_styles_do_not_write_colors():
    """The colors come only from the theme.

    Case: a color written in the styles does not change with the theme.
    Affects: hdock.tcss
    How: hexadecimal and rgb() values are searched for.
    """
    source = (Path(hdock.tui.__file__).parent / "hdock.tcss").read_text(encoding="utf-8")
    assert re.findall(r":[^;{}]*(?:#[0-9a-fA-F]{3,8}\b|rgba?\()[^;{}]*;", source) == []


def test_tui_needs_a_terminal(cli, monkeypatch):
    """Without a terminal, `hdock tui` is an incorrect use.

    Case: in a script, the interface fills the output with control sequences.
    Affects: cli.tui
    How: with the input redirected; the interface must not start.
    """
    monkeypatch.setattr(HdockApp, "run", lambda self: pytest.fail("It started"))
    result = cli("tui")
    assert result.code == 2
    assert "terminal" in result.err


def test_tui_exits_with_the_code_of_the_interface(cli, monkeypatch):
    """`hdock tui` exits with the code the interface closed with.

    Case: the host is not ready and the command ends as if everything were fine.
    Affects: cli.tui
    How: an interface that closes with 3.
    """
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(HdockApp, "run", lambda self: self.exit(return_code=3))
    assert cli("tui", terminal=True).code == 3


@pytest.mark.parametrize(
    ("state", "hints", "calls"),
    [
        (
            State.RUNNING,
            ["Enter  Open a shell", "x      Stop", "d      Delete"],
            ["shell", "stop"],
        ),
        (
            State.STOPPED,
            ["Enter  Start and open", "s      Start only", "a      Archive", "d      Delete"],
            ["shell", "start", "archive"],
        ),
        (
            State.NO_CONTAINER,
            ["Enter  Start and open", "s      Start only", "a      Archive", "d      Delete"],
            ["shell", "start", "archive"],
        ),
        (State.NO_WORKSPACE, ["d      Delete the container"], []),
    ],
)
@pytest.mark.parametrize("size", [WIDE, NARROW])
def test_each_state_has_its_actions(core, state, hints, calls, size):
    """In each state only its actions are shown, and the other keys do nothing.

    Case: `s` on an engagement that is already running does something, or an engagement without a
        container cannot be used again.
    Affects: tui.detail.ACTIONS, tui.main_screen
    How: every key in each state; the engagement goes back to it before the next key. `d` only
        opens a dialog, and Esc closes it.
    """

    async def scenario(terminal):
        shown = [hint for hint in terminal.main.query("#actions KeyHint") if hint.display]
        assert len(shown) == len(hints)
        for hint in hints:
            assert hint in terminal.text
        for key in ("enter", "s", "x", "a", "d"):
            core.statuses = [engagement("lab-web", state)]
            await terminal.refresh()
            await terminal.press(key)
            if terminal.app.screen is not terminal.main:
                await terminal.press("escape")
        assert sorted(call[0] for call in core.calls) == sorted(calls)

    core.statuses = [engagement("lab-web", state)]
    use(scenario, size)


@pytest.mark.parametrize("size", [WIDE, (110, 24)])
def test_missing_container_can_be_created_again(core, size):
    """The details say that starting it creates a container, and that the files are kept.

    Case: the user believes that the engagement is lost and deletes its data.
    Affects: tui.detail.Detail
    How: an engagement without a container, also in the smallest size that shows warnings.
    """

    async def scenario(terminal):
        shown = " ".join(terminal.text.replace("│", " ").split())
        assert "its files are kept" in shown
        assert "with the same image" in shown

    core.statuses = [engagement("lab-web", State.NO_CONTAINER)]
    use(scenario, size)


def test_only_enter_opens_the_shell(core):
    """A click on the selected row does not open the shell; Enter does.

    Case: a click to focus the table starts a container that was stopped on purpose.
    Affects: tui.tables.EngagementsTable
    How: two clicks on the selected row and then Enter.
    """

    async def scenario(terminal):
        for _ in range(2):
            await terminal.pilot.click("#engagements", offset=(3, 1))
        await terminal.settle()
        assert terminal.selected == "lab-demo"
        assert core.calls == []
        await terminal.press("enter")
        assert [call[:2] for call in core.calls] == [("shell", "lab-demo")]

    use(scenario)


def test_hints_can_be_clicked(core):
    """Clicking an action of the detail does the same as its key.

    Case: the action is looked up in the wrong place and the click does nothing.
    Affects: tui.widgets.KeyHint
    How: a click on the second action of a running engagement, which is stopping it.
    """

    async def scenario(terminal):
        hints = list(terminal.main.query("#actions KeyHint"))
        await terminal.pilot.click(hints[1])
        await terminal.settle()
        assert core.calls == [("stop", "lab-demo")]

    use(scenario)


def test_action_under_way_is_shown_and_not_repeated(core, monkeypatch):
    """While a container stops, its row says so and takes no more actions. The others do.

    Case: stopping takes ten seconds, nothing seems to happen, and the user presses again.
    Affects: tui.actions.Actions, tui.main_screen
    How: a stop that does not end until another engagement has been started.
    """
    release = threading.Event()
    stop = core.stop

    def slow(engagement_id):
        release.wait(10)
        return stop(engagement_id)

    async def scenario(terminal):
        await terminal.pilot.press("x")
        await terminal.pilot.pause()
        assert terminal.text.count("stopping…") == 2
        assert "Stop, closing" not in terminal.text
        await terminal.pilot.press("x", "enter", "j", "s")
        await terminal.until(lambda: "lab-web: running" in terminal.text)
        assert core.calls == [("start", "lab-web")]
        # A refresh in the meantime does not bring back the old state.
        terminal.main.reload()
        await terminal.until(lambda: not terminal.main._reading)
        assert "stopping…" in terminal.text
        release.set()
        await terminal.settle()
        assert core.calls == [("start", "lab-web"), ("stop", "lab-demo")]
        assert "lab-demo: stopped" in terminal.text
        assert "stopping…" not in terminal.text
        assert re.search(r"lab-demo +stopped", terminal.text)

    monkeypatch.setattr(engagements, "stop", slow)
    try:
        use(scenario)
    finally:
        release.set()


def test_old_read_does_not_undo_an_action(core, monkeypatch):
    """A read that started before the action ended does not show the old state.

    Case: after stopping, the row says "running" again for five seconds.
    Affects: tui.actions.Actions, tui.main_screen
    How: a read takes its data and does not deliver it until the stop has ended.
    """
    release = threading.Event()
    read = core.list_engagements

    def slow():
        statuses = read()
        release.wait(10)
        return statuses

    async def scenario(terminal):
        monkeypatch.setattr(inventory, "list_all", slow)
        terminal.main.reload()
        await terminal.until(lambda: core.reads == 2)
        await terminal.pilot.press("x")
        await terminal.until(lambda: "lab-demo: stopped" in terminal.text)
        monkeypatch.setattr(inventory, "list_all", read)
        release.set()
        states = set()

        def ended():
            states.update(re.findall(r"lab-demo +(running|stopped) ", terminal.text))
            return core.reads == 3 and "stopping…" not in terminal.text

        await terminal.until(ended)
        assert states == {"stopped"}

    try:
        use(scenario)
    finally:
        release.set()


@pytest.mark.parametrize(
    ("result", "messages"),
    [
        (ActionResult(changed=False), ["lab-demo: was already stopped"]),
        (
            ActionResult(changed=True, warning="[b]not[/] logged."),
            ["lab-demo: stopped", "[b]not[/] logged."],
        ),
    ],
)
def test_result_of_an_action_is_told(core, result, messages):
    """The user is told how the action ended, warnings included.

    Case: an action that was not logged looks as if it had been.
    Affects: tui.flows
    How: a stop that changes nothing, and one that `core` answers with a warning.
    """
    core.result = result

    async def scenario(terminal):
        await terminal.press("x")
        for message in messages:
            assert message in terminal.text

    use(scenario)


def test_failed_action_does_not_close_the_tui(core):
    """An action that fails shows its whole message, and the TUI goes on.

    Case: a container that does not start leaves its row as "starting…" forever.
    Affects: tui.actions.Actions, tui.flows
    How: a start that fails, and again once the cause is solved.
    """
    core.action_error = PodmanError("Podman failed\nport already in use")

    async def scenario(terminal):
        await terminal.press("j", "s")
        assert "Podman failed" in terminal.text
        assert "port already in use" in terminal.text
        await terminal.press("escape")
        assert re.search(r"lab-web +stopped", terminal.text)
        core.action_error = None
        await terminal.press("s")
        assert re.search(r"lab-web +running", terminal.text)

    use(scenario)


def test_shell_gets_the_terminal_and_the_tui_comes_back(core, monkeypatch):
    """The shell receives the type of terminal, and on closing it the data is refreshed.

    Case: the shell has no colors, or the engagement it started is still shown as stopped.
    Affects: tui.flows.Flows.open_shell, tui.terminal
    How: a shell on a stopped engagement, with TERM and COLORTERM.
    """
    monkeypatch.setenv("TERM", "xterm-kitty")
    monkeypatch.setenv("COLORTERM", "truecolor")

    async def scenario(terminal):
        await terminal.press("j", "enter")
        assert core.calls == [("shell", "lab-web", "xterm-kitty", "truecolor")]
        assert re.search(r"lab-web +running", terminal.text)
        assert "cut off" not in terminal.text

    use(scenario)


def test_warning_after_the_shell_is_shown(core):
    """What `core` warns about when the shell closes is shown on coming back.

    Case: the logs were deleted during the session, and nobody finds out.
    Affects: tui.flows.Flows.open_shell
    How: a shell that ends normally, with a warning.
    """
    core.shell_warning = "lab-demo: part of the logs was missing"

    async def scenario(terminal):
        await terminal.press("enter")
        assert "part of the logs was missing" in terminal.text
        assert "cut off" not in terminal.text

    use(scenario)


def test_shell_cut_off_is_told(core):
    """If the container stops with the shell open, the user is told.

    Case: the shell disappears without explanation.
    Affects: tui.flows.Flows.open_shell
    How: a shell after which the container is no longer running.
    """
    core.shell = lambda: False

    async def scenario(terminal):
        await terminal.press("enter")
        assert "the session was cut off" in terminal.text

    use(scenario)


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (HdockError("It will not be started."), "It will not be started."),
        (RuntimeError("odd"), "Unexpected error: RuntimeError('odd')"),
        (None, "interrupted with Ctrl+C"),
    ],
)
def test_failed_shell_does_not_close_the_tui(core, failure, expected):
    """Whatever happens in the shell, the TUI comes back and says it.

    Case: Ctrl+C while the container starts closes the whole TUI, because asyncio takes it.
    Affects: tui.flows.Flows.open_shell, tui.terminal.open_shell
    How: a shell that raises each error; the last one is a real SIGINT to the process. Then
        asyncio must have its handler back.
    """

    def fail():
        if failure is None:
            signal.raise_signal(signal.SIGINT)
        raise failure

    core.shell = fail

    async def scenario(terminal):
        handler = signal.getsignal(signal.SIGINT)
        await terminal.press("enter")
        assert expected in terminal.text
        assert signal.getsignal(signal.SIGINT) is handler
        await terminal.press("escape")
        await terminal.press("x")
        assert core.calls[-1] == ("stop", "lab-demo")

    use(scenario)


@pytest.mark.parametrize("error", [None, PodmanError("It did not stop")])
def test_quitting_waits_for_the_action(core, monkeypatch, error):
    """On quitting in the middle of an action, the terminal says what is missing and waits.

    Case: the TUI closes at once and nobody finds out that the container did not stop.
    Affects: tui.app, tui.actions.Actions.finish
    How: `q` twice during a stop that ends when the message has been written.
    """
    core.action_error = error
    release = threading.Event()
    stop = core.stop
    printed = []

    def slow(engagement_id):
        release.wait(10)
        return stop(engagement_id)

    async def quit_midway(pilot):
        terminal = Terminal(pilot.app, pilot)
        await terminal.settle()
        await pilot.press("x")
        await pilot.press("q", "q")

    def write(text):
        printed.append(text)
        release.set()

    monkeypatch.setattr(engagements, "stop", slow)
    monkeypatch.setattr(terminal_module, "write", write)
    try:
        if error is None:
            HdockApp().run(headless=True, size=WIDE, auto_pilot=quit_midway)
        else:
            with pytest.raises(HdockError, match="It did not stop"):
                HdockApp().run(headless=True, size=WIDE, auto_pilot=quit_midway)
    finally:
        release.set()
    assert printed == ["Finishing: stopping lab-demo…"]
    assert core.calls == [("stop", "lab-demo")]


def test_tui_can_be_closed_at_any_moment(core):
    """Closing the TUI is clean, whatever it was doing, and the action is carried out.

    Case: `q` right after `x` waits forever, or during a refresh it ends with a traceback.
    Affects: tui.app, tui.main_screen, tui.actions, tui.detail.Detail
    How: a stop and, after a growing number of turns of the event loop, the exit.
    """
    for turns in (0, 1, 2, 3, 5, 8, 13, 21, 34, 55, 89):
        core.calls.clear()
        core.statuses = [engagement("lab-demo", State.RUNNING)]

        async def quit_after(pilot, turns=turns):
            await Terminal(pilot.app, pilot).settle()
            await pilot.app.screen.run_action("stop")
            for _ in range(turns):
                await asyncio.sleep(0)
            pilot.app.exit()

        app = HdockApp()
        app.run(headless=True, size=WIDE, auto_pilot=quit_after)
        assert app.return_code == 0, turns
        assert core.calls == [("stop", "lab-demo")], turns


def test_tui_can_be_closed_while_creating(core):
    """Closing the TUI during a creation, even one that fails, waits for it and tells the error.

    Case: the ID was taken, but the TUI closes without saying that nothing was created.
    Affects: tui.app, tui.actions, tui.new_dialogs.NewScreen
    How: a creation that fails and, after a growing number of turns of the event loop, the
        exit. If the dialog had time to show the error, it is not repeated.
    """
    for turns in (0, 1, 2, 3, 5, 8, 13, 21, 34):
        core.calls.clear()
        core.action_error = HdockError("It already exists")

        async def quit_after(pilot, turns=turns):
            terminal = Terminal(pilot.app, pilot)
            await terminal.settle()
            await terminal.press("n")
            await terminal.type("new-lab")
            pilot.app.screen._submit()
            for _ in range(turns):
                await asyncio.sleep(0)
            pilot.app.exit()

        app = HdockApp()
        told = False
        try:
            app.run(headless=True, size=WIDE, auto_pilot=quit_after)
        except HdockError as error:
            told = str(error) == "It already exists"
        assert app.return_code == 0, turns
        assert told or not app._main._actions.untold, turns
        assert [call[0] for call in core.calls] == ["create"], turns


@pytest.mark.parametrize("error", [None, HdockError("It already exists")])
def test_creation_that_ends_while_closing(core, monkeypatch, error):
    """A creation that ends while Textual is closing does not touch the widgets, already removed.

    Case: Ctrl+Q while creating ends with a Python error, or hides that nothing was created.
    Affects: tui.main_screen, tui.app
    How: a real terminal takes a while to close, and the test driver does not: it is made to
        wait, and the creation ends in that time.
    """
    core.action_error = error
    create = core.create
    app = HdockApp()
    ended = []

    def create_while_closing(*values):
        limit = time.monotonic() + 10
        while app.is_running and time.monotonic() < limit:
            time.sleep(0.001)
        ended.append(not app.is_running)
        create(*values)

    async def slow_removal(*values):
        await remove(*values)
        await asyncio.sleep(0.1)

    remove = app._prune
    monkeypatch.setattr(app, "_prune", slow_removal)
    monkeypatch.setattr(creation, "create", create_while_closing)

    async def quit_at_once(pilot):
        terminal = Terminal(app, pilot)
        await terminal.settle()
        await terminal.press("n")
        await terminal.type("new-lab")
        app.screen._submit()
        app.exit()

    if error is None:
        app.run(headless=True, size=WIDE, auto_pilot=quit_at_once)
    else:
        with pytest.raises(HdockError, match="It already exists"):
            app.run(headless=True, size=WIDE, auto_pilot=quit_at_once)
    assert app.return_code == 0
    assert ended == [True]


def test_new_engagement_is_created_and_selected(core):
    """What is typed reaches `core`, and the new engagement ends up selected.

    Case: after creating it, Enter opens the shell of the one that was selected before.
    Affects: tui.new_dialogs.NewScreen, tui.flows, tui.main_screen
    How: an ID with the keys of the main screen, a description and Enter; the new one is not
        the first of the list, and the images were being shown at 80x24.
    """

    async def scenario(terminal):
        await terminal.press("i", "n", *"lab-qxs", "tab", *"SMB x")
        assert "~/.local/share/hdock/workspaces/lab-qxs" in terminal.text
        await terminal.press("enter")
        assert core.calls == [("create", "lab-qxs", "hdock:new", "SMB x")]
        assert terminal.app.screen is terminal.main
        assert "lab-qxs: created" in terminal.text
        assert terminal.selected == "lab-qxs"
        await terminal.press("enter")
        assert core.calls[-1][:2] == ("shell", "lab-qxs")

    use(scenario, NARROW)


@pytest.mark.parametrize("engagement_id", ["", "ab", "Lab", "lab-", "a" * 41])
def test_invalid_id_cannot_be_created(core, engagement_id):
    """With an invalid ID neither Enter nor the button do anything.

    Case: the user finds out that the ID is not valid after filling in everything.
    Affects: tui.new_dialogs.NewScreen
    How: several invalid IDs and Enter, and then one that is valid.
    """

    async def scenario(terminal):
        await terminal.press("n")
        await terminal.type(engagement_id)
        await terminal.press("enter")
        dialog = terminal.app.screen
        assert dialog.query_one("#create").disabled
        assert dialog.query_one("#rule").has_class("-invalid") == bool(engagement_id)
        assert core.calls == []
        dialog.query_one("#id").clear()
        await terminal.type("lab")
        assert not dialog.query_one("#create").disabled
        assert not dialog.query_one("#rule").has_class("-invalid")

    use(scenario)


def test_image_can_be_chosen(core):
    """The newest image is marked, the old ones carry a warning, and any can be chosen.

    Case: the engagement is created with an image that is not the one marked.
    Affects: tui.new_dialogs.NewScreen
    How: two images, one of them ten days old, which is chosen with the keyboard.
    """
    core.images.append(built("old", "2026-12-14T10:00:00+01:00"))

    async def scenario(terminal):
        await terminal.press("n", *"lab-smb", "tab", "tab")
        assert re.search(r"●\W+hdock:new +today 09:48 ", terminal.text)
        assert re.search(r"○\W+hdock:old", terminal.text)
        assert "10 days ago, rebuild it" in terminal.text
        assert terminal.text.count("rebuild it") == 1
        await terminal.press("down", "enter", "tab", "enter")
        assert core.calls == [("create", "lab-smb", "hdock:old", "")]

    use(scenario)


def test_arrows_move_between_the_fields(core):
    """The whole dialog can be used with the arrows, without the mouse or Tab.

    Case: the arrows go round the image list and never leave it, or change the image on the way.
    Affects: tui.new_dialogs.NewScreen
    How: down from the ID to the last button and back up, with two images; then the second one
        is chosen on the way to Create.
    """
    core.images.append(built("old", "2026-12-14T10:00:00+01:00"))

    async def scenario(terminal):
        def place():
            focused = terminal.app.focused
            if focused.id is not None:
                return focused.id
            return focused.query_one(".-selected").label.plain.split()[0]

        await terminal.press("n", *"lab-smb")
        way = ["id", "text", "hdock:new", "hdock:old", "create", "cancel"]
        for expected in way[1:]:
            await terminal.press("down")
            assert place() == expected
        assert terminal.app.screen.query_one("RadioSet").pressed_index == 0
        await terminal.press("left")
        assert place() == "create"
        await terminal.press("right")
        assert place() == "cancel"
        for expected in reversed(way[:-1]):
            await terminal.press("up")
            assert place() == expected
        await terminal.press("down", "down", "down", "space", "down", "enter")
        assert core.calls == [("create", "lab-smb", "hdock:old", "")]

    use(scenario)


def test_failed_creation_keeps_what_was_typed(core):
    """The error is shown inside the dialog, and it can be corrected and tried again.

    Case: the ID already exists and the description has to be typed again.
    Affects: tui.new_dialogs.NewScreen, tui.flows.Flows.create
    How: a creation that fails, a digit added to the ID and another attempt that works. The
        engagement that already had the ID must not look as if it were being created.
    """
    core.action_error = HdockError("The workspace [b]lab-web[/] already exists.")

    async def scenario(terminal):
        await terminal.press("n", *"lab-web", "tab", *"SMB", "enter")
        assert "The workspace [b]lab-web[/] already exists." in terminal.text
        assert "creating…" not in terminal.text
        core.action_error = None
        await terminal.press("2")
        assert "already exists" not in terminal.text
        await terminal.press("enter")
        assert core.calls[-1] == ("create", "lab-web2", "hdock:new", "SMB")
        assert terminal.selected == "lab-web2"

    use(scenario)


def test_creation_without_a_record_is_shown(core, monkeypatch):
    """If it is created but not logged, closing the dialog shows it in the list.

    Case: the dialog says that it failed, and the engagement exists without the user knowing.
    Affects: tui.main_screen
    How: a creation that adds the engagement and then fails to log it; the dialog is cancelled.
    """

    async def scenario(terminal):
        create = core.create

        def unlogged(*values):
            create(*values)
            raise JournalError("The action create was done, but it was not logged.")

        monkeypatch.setattr(creation, "create", unlogged)
        await terminal.press("n", *"new-lab", "enter")
        assert "it was not logged" in terminal.text
        await terminal.press("escape")
        assert "new-lab" in terminal.text

    use(scenario)


def test_dialog_stays_while_creating(core, monkeypatch):
    """While it is being created, the dialog says so and cannot be closed or repeated.

    Case: a second Enter tries to create it twice, and the error hides that it was created.
    Affects: tui.new_dialogs.NewScreen
    How: a creation that does not end until Enter and Esc have been pressed.
    """
    release = threading.Event()
    create = core.create

    def slow(*values):
        release.wait(10)
        create(*values)

    monkeypatch.setattr(creation, "create", slow)

    async def scenario(terminal):
        await terminal.press("n", *"new-lab")
        await terminal.pilot.press("enter")
        await terminal.pilot.pause()
        assert "Creating…" in terminal.text
        await terminal.pilot.press("enter", "escape")
        assert isinstance(terminal.app.screen, NewScreen)
        release.set()
        await terminal.settle()
        assert terminal.app.screen is terminal.main
        assert [call[0] for call in core.calls] == ["create"]

    try:
        use(scenario)
    finally:
        release.set()


def test_dialog_can_be_cancelled(core):
    """Esc and Cancel close the dialog without creating anything.

    Case: Esc with a valid ID creates the engagement.
    Affects: tui.new_dialogs.NewScreen
    How: a valid ID and each way of cancelling.
    """

    async def scenario(terminal):
        await terminal.press("n", *"new-lab", "escape")
        assert terminal.app.screen is terminal.main
        await terminal.press("n", *"new-lab")
        await terminal.pilot.click("#cancel")
        await terminal.settle()
        assert terminal.app.screen is terminal.main
        assert core.calls == []

    use(scenario)


def test_creation_needs_an_image(core, builder):
    """Without images, the dialog offers to build one, or says that one is on its way.

    Case: the dialog opens with an empty list, and creating fails with a Python error.
    Affects: tui.main_screen, tui.dialogs.ConfirmScreen, tui.dialogs.NoticeScreen
    How: `n` without images, building from there, and `n` again during the build.
    """
    core.images = []

    async def scenario(terminal):
        await terminal.press("n")
        assert "There are no images, and an engagement needs one." in terminal.text
        await terminal.press("escape")
        assert terminal.app.screen is terminal.main
        await terminal.press("n", "enter")
        assert isinstance(terminal.app.screen, BuildScreen)
        await terminal.press("enter")
        await terminal.press("n")
        assert "Wait for the build to end." in terminal.text
        await terminal.press("enter")
        assert terminal.app.screen is terminal.main

    use(scenario)


def test_creation_dialog_fits_the_smallest_terminal(core):
    """With many images, a long ID and a long error, the buttons are still on the screen.

    Case: after a month of builds, the button to create is below the end of the screen.
    Affects: tui.new_dialogs.NewScreen, hdock.tcss
    How: twenty images, an ID of 40 characters and an error of ten lines, at 80x24.
    """
    core.images = [built("image-{}".format(n), "2026-12-24T09:48:00+01:00") for n in range(20)]
    core.action_error = HdockError("\n".join(["reason"] * 10))

    async def scenario(terminal):
        await terminal.press("n")
        await terminal.type("a" * 40)
        await terminal.press("enter")
        assert "reason" in terminal.text
        assert re.search(r"Create +Cancel", terminal.text)
        assert "─ New engagement" in terminal.text
        assert terminal.text.splitlines()[-1].startswith("╰")

    use(scenario, NARROW)


def test_steps_are_the_ones_of_the_containerfile():
    """The steps shown as pending are the ones that the build announces, in the same order.

    Case: a step is added to the Containerfile and the panel says "step 6 of 5".
    Affects: tui.build.STEPS, resources/images/Containerfile
    How: the lines that `core` recognizes as steps, plus the download, which `core` announces.
    """
    file = Path(hdock.tui.__file__).parents[1] / "resources" / "images" / "Containerfile"
    # Without the comment that explains them.
    lines = [line for line in file.read_text(encoding="utf-8").splitlines() if line[:1] != "#"]
    found = re.findall('echo "{}(.+?)"'.format(STEP_MARKER), "\n".join(lines))
    assert ("Downloading Kali", *found) == STEPS


def test_build_is_followed_until_the_image_is_listed(core, builder):
    """The panel shows each step and the output, and at the end the image is in the list.

    Case: the build ends and nothing says so, or the new image cannot be used until a refresh.
    Affects: tui.build, tui.main_screen, tui.new_dialogs.BuildScreen
    How: a build with two steps and lines with color and with markup; `b` during it must not
        start another one; and then `n`, which must offer the new image.
    """

    async def scenario(terminal):
        assert "Building" not in terminal.text
        await terminal.press("b", "enter")
        assert builder.modes == [["light"]]
        builder.step(STEPS[0])
        builder.step(STEPS[1])
        builder.line("\x1b[31mUnpacking\x1b[0m [bold]nmap[/]")
        await terminal.shows("Unpacking [bold]nmap[/]")
        assert re.search(r"─ Building light, \d+s, step 2 of 5 ─", terminal.text)
        assert re.search(r"done +Downloading Kali +\d+s", terminal.text)
        assert re.search(r"now +Installing packages +\d+s", terminal.text)
        assert "Configuring the shell" in terminal.text
        await terminal.press("l")
        assert "Now Installing packages" in terminal.text
        assert "Unpacking" not in terminal.text
        await terminal.press("b")
        assert "Unpacking" in terminal.text
        assert builder.modes == [["light"]]
        builder.end()
        await terminal.shows("hdock:light-2026.12.24: built")
        await terminal.settle()
        assert "Built hdock:light-2026.12.24 in" in terminal.text
        assert "Cancel the build" not in terminal.text
        await terminal.press("l")
        assert "─ Last build" in terminal.text
        assert "Done hdock:light-2026.12.24 in" in terminal.text
        assert re.search(r"hdock:light-2026.12.24 +light +today 16:40", terminal.text)
        await terminal.press("n")
        assert re.search(r"●\W+hdock:light-2026.12.24 ", terminal.text)

    use(scenario)


def test_unknown_step_is_shown(core, builder):
    """A step that the TUI does not know is one more, and its name is not markup.

    Case: a program of the build writes a line like the ones of the steps and closes the TUI.
    Affects: tui.build
    How: a step with markup in its name.
    """

    async def scenario(terminal):
        await terminal.press("b", "enter")
        builder.step(STEPS[0])
        builder.step("[red]Other[/b]")
        await terminal.shows("step 2 of 6")
        assert "[red]Other[/b]" in terminal.text

    use(scenario)


def test_build_goes_on_during_a_shell(core, builder):
    """The build does not wait for the screen, which is blocked while a shell is open.

    Case: a shell is open for an hour, and on closing it the build is where it was.
    Affects: tui.build.Build, tui.flows.Flows.open_shell
    How: the simulated shell blocks the main thread until the build has ended, with more output
        than is shown at once.
    """

    def shell():
        builder.step(STEPS[0])
        for number in range(1300):
            builder.line("line {}".format(number))
        builder.end()
        # On the main thread, which here belongs to the shell.
        return build.ended.wait(10)

    async def scenario(terminal):
        nonlocal build
        core.shell = shell
        await terminal.press("b", "enter")
        build = terminal.main._build_panel.build
        await terminal.press("enter")
        assert core.calls[-1][0] == "shell"
        await terminal.shows("Built hdock:light-2026.12.24")
        # The notification covers the very last one.
        await terminal.shows("line 1298")
        assert "cut off" not in terminal.text

    build = None
    use(scenario)


def test_failed_build_shows_its_cause(core, builder):
    """If the build fails, its output unfolds with the whole error, and the TUI goes on.

    Case: the panel says that it failed, and the cause is hidden or cut at the edge.
    Affects: tui.build
    How: a failure with the output folded, with a long line in the error, at 80x24; and then
        another build, which must not show anything of the first one.
    """
    reason = "The following packages have unmet dependencies: " + "nmap " * 12 + "END"

    async def scenario(terminal):
        await terminal.press("b", "enter", "l")
        builder.step(STEPS[0])
        builder.line("E: broken")
        builder.end(PodmanError("podman build failed.\n" + reason))
        await terminal.shows("END")
        assert re.search(r"─ Failed after \d+s ─", terminal.text)
        assert "E: broken" in terminal.text
        assert "podman build failed." in terminal.text
        await terminal.press("l")
        assert re.search(r"Failed after \d+s: podman build failed\.", terminal.text)
        assert "Cancel" not in terminal.text
        await terminal.press("b", "enter")
        builder.line("second")
        await terminal.shows("second")
        assert "E: broken" not in terminal.text
        assert builder.modes == [["light"]] * 2

    use(scenario, NARROW)


def test_build_can_be_cancelled(core, builder):
    """`c` asks first, and the build stops at its next line, without an error or an image.

    Case: `c` by mistake loses several minutes, or the panel says that it was cancelled while
        Podman goes on.
    Affects: tui.build, tui.dialogs.ConfirmScreen
    How: `c` with Esc and with Enter, which must not cancel; then it is accepted, and the build
        writes its next line later.
    """

    async def scenario(terminal):
        await terminal.press("c")
        assert terminal.app.screen is terminal.main
        await terminal.press("b", "enter")
        builder.step(STEPS[0])
        await terminal.press("c", "escape")
        await terminal.press("c", "enter")
        builder.line("still going")
        await terminal.shows("still going")
        await terminal.press("c", "left", "enter")
        assert "Cancelling the build of light" in terminal.text
        assert "c Cancel" not in terminal.text
        await terminal.press("c")
        assert terminal.app.screen is terminal.main
        assert not builder.stopped
        builder.line("one more")
        await terminal.shows("Cancelled after")
        assert builder.stopped
        assert re.search(r"stop +Downloading Kali", terminal.text)
        assert terminal.app.screen is terminal.main
        assert [image.tag for image in core.images] == ["hdock:new"]
        await terminal.press("b")
        assert isinstance(terminal.app.screen, BuildScreen)

    use(scenario)


@pytest.mark.parametrize("late", [False, True])
def test_quitting_cancels_the_build(core, builder, capsys, late):
    """Quitting asks if a build is under way, and then waits for it to stop.

    Case: Podman goes on after closing hdock, or an image appears without anything saying so.
    Affects: tui.app, tui.main_screen.MainScreen.finish
    How: `q` and Ctrl+Q with every way of staying, and then quitting. The build stops 0.3
        seconds later or, if it is too late to cancel it, ends with an image.
    """

    async def scenario(terminal):
        await terminal.press("b", "enter")
        builder.step(STEPS[0])
        for key in ("q", "ctrl+q"):
            for answer in ("escape", "enter"):
                await terminal.press(key)
                assert "A build is running. Quitting cancels it." in terminal.text
                # A second one does not open another question.
                await terminal.press("ctrl+q")
                await terminal.press(answer)
                assert terminal.app.screen is terminal.main
        await terminal.pilot.press("q", "left")
        threading.Thread(target=end_later, args=(app._main._build_panel.build,)).start()
        await terminal.pilot.press("enter")

    def end_later(build):
        while not build.cancelled:
            time.sleep(0.01)
        time.sleep(0.3)
        if late:
            builder.end()
        else:
            builder.line("more")

    async def pilot_scenario(pilot):
        terminal = Terminal(app, pilot)
        await terminal.settle()
        await scenario(terminal)

    app = HdockApp()
    app.run(headless=True, size=WIDE, auto_pilot=pilot_scenario)
    assert app.return_code == 0
    assert app._main._build_panel.build.ended.is_set()
    assert builder.stopped == (not late)
    shown = capsys.readouterr().err
    assert "Stopping the build…" in shown
    assert ("already finished: hdock:light-2026.12.24" in shown) == late


def test_quitting_after_a_build_does_not_ask(core, builder):
    """With the build ended, quitting asks nothing about it.

    Case: the question appears for a build that ended an hour ago.
    Affects: tui.app
    How: a whole build and `q` twice.
    """

    async def scenario(terminal):
        await terminal.press("b", "enter")
        builder.end()
        await terminal.shows("Built hdock")
        await terminal.pilot.press("q", "q")

    assert use(scenario).return_code == 0


def test_one_q_does_not_quit(core, monkeypatch):
    """`q` quits only if it is pressed again soon, and until then the TUI says so.

    Case: a `q` pressed by mistake closes the TUI, or it adds up with one from an hour ago.
    Affects: tui.main_screen.MainScreen.action_quit
    How: two too far apart, with a simulated time limit, and then two in a row.
    """

    async def scenario(terminal):
        await terminal.press("q")
        assert "Press q again to quit" in terminal.text
        monkeypatch.setattr(main_screen, "QUIT_SECONDS", -1)
        await terminal.press("q")
        assert terminal.app.is_running
        assert terminal.app.return_code is None
        monkeypatch.setattr(main_screen, "QUIT_SECONDS", 60)
        await terminal.pilot.press("q")

    assert use(scenario).return_code == 0


def test_ctrl_q_quits_at_once(core):
    """Ctrl+Q does not need to be repeated.

    Case: it stops working from a dialog or asks for a second one, like `q`.
    Affects: tui.app.HdockApp.action_quit
    How: Ctrl+Q with the creation dialog open.
    """

    async def scenario(terminal):
        await terminal.press("n")
        await terminal.pilot.press("ctrl+q")

    assert use(scenario).return_code == 0


def test_modes_are_chosen_before_building(core, builder, monkeypatch):
    """With several modes none is marked, and it can only be built with at least one.

    Case: it builds a mode that nobody asked for, or an empty list reaches `core`.
    Affects: tui.new_dialogs.BuildScreen
    How: three modes, of which two are marked with the arrows and the space bar.
    """
    monkeypatch.setattr(tools, "available_modes", lambda: ["ad", "light", "web"])

    async def scenario(terminal):
        await terminal.press("b")
        dialog = terminal.app.screen
        assert dialog.query_one("#start").disabled
        await terminal.press("space")
        assert not dialog.query_one("#start").disabled
        await terminal.press("space")
        assert dialog.query_one("#start").disabled
        await terminal.press("space", "down", "down", "space", "down", "enter")
        assert builder.modes == [["ad", "web"]]

    use(scenario)


@pytest.mark.parametrize("size", [WIDE, (153, 34), (120, 26), NARROW])
def test_build_panel_fits_the_terminal(core, builder, size):
    """In every size, the build shows how to fold it and how to cancel it, and nothing is cut.

    Case: in a short terminal the keys are below the edge, and the build cannot be cancelled.
    Affects: tui.build.BuildPanel, hdock.tcss
    How: a build under way, unfolded and folded, with the focus on what gets hidden.
    """

    async def scenario(terminal):
        await terminal.press("b", "enter")
        builder.step(STEPS[0])
        builder.line("Unpacking nmap")
        await terminal.shows("Unpacking nmap")
        assert "step 1 of 5" in terminal.text
        assert "l Hide output" in terminal.text
        assert "c Cancel" in terminal.text
        assert "lab-demo" in terminal.text
        assert terminal.text.splitlines()[-1].rstrip().endswith("q Quit")
        terminal.main.query_one("#output").focus()
        await terminal.press("l")
        assert terminal.app.focused.id == "engagements"
        assert "Now Downloading Kali" in terminal.text
        assert "l Show output   c Cancel" in terminal.text
        assert terminal.text.splitlines()[-1].rstrip().endswith("q Quit")

    use(scenario, size)


@pytest.mark.parametrize("typed", ["", "lab-we", "LAB-WEB", "lab-web ", "lab-web2", "lab-demo"])
def test_nothing_is_deleted_without_the_exact_name(core, typed):
    """With anything but the exact name, Enter keeps the engagement and the button is disabled.

    Case: the data of an engagement is lost with a typo or by pressing Enter.
    Affects: tui.delete_dialogs.DeleteScreen, tui.flows
    How: names that are almost the right one, with the button, with Enter and with Esc.
    """

    async def scenario(terminal):
        for way in ("click", "enter", "escape"):
            await terminal.press("k", "j", "d")
            dialog = terminal.app.screen
            await terminal.type(typed)
            assert dialog.query_one("#confirm").disabled
            if way == "click":
                await terminal.pilot.click("#confirm")
                assert terminal.app.screen is dialog
                await terminal.press("escape")
            else:
                await terminal.press(way)
            assert terminal.app.screen is terminal.main
        assert core.calls == []
        assert len(core.statuses) == 2

    use(scenario)


@pytest.mark.parametrize("way", ["enter", "click"])
def test_engagement_is_deleted_with_its_name(core, way):
    """The dialog shows what would be lost, and with the exact name it is deleted.

    Case: the dialog shows the data of another engagement, or the deleted one is still listed.
    Affects: tui.delete_dialogs.DeleteScreen, tui.flows
    How: the second one of the list, with Enter and with the button.
    """

    async def scenario(terminal):
        await terminal.press("j", "d")
        text = terminal.text
        assert "─ Delete lab-web ─" in text
        for name, value in (
            ("Created", "3 days ago"),
            ("Last change", "1 hour ago"),
            ("Contents", "23 files, 4.1 MB"),
            ("Directory", "~/.local/share/hdock/workspaces/lab-web"),
            ("Container", "stopped"),
        ):
            assert re.search("{} +{}".format(name, value), text)
        assert "Anything in the container outside /workspace is lost" in text
        await terminal.type("lab-web")
        if way == "enter":
            await terminal.press("enter")
        else:
            await terminal.pilot.click("#confirm")
            await terminal.settle()
        assert core.calls == [("delete", "lab-web")]
        assert "lab-web: deleted" in terminal.text
        assert terminal.selected == "lab-demo"
        assert "2026-12-23" in terminal.text

    use(scenario)


@pytest.mark.parametrize(
    ("state", "container", "archive"),
    [
        (State.RUNNING, True, False),
        (State.STOPPED, True, True),
        (State.NO_CONTAINER, False, True),
    ],
)
def test_delete_dialog_depends_on_the_container(core, state, container, archive):
    """The container is only mentioned if there is one, and a running one cannot be archived.

    Case: "Archive first" on a running engagement always ends in an error.
    Affects: tui.delete_dialogs.DeleteScreen
    How: each state that has a workspace.
    """
    core.statuses = [engagement("lab-web", state)]

    async def scenario(terminal):
        await terminal.press("d")
        assert ("outside /workspace" in terminal.text) == container
        assert bool(re.search(r"Container +" + state.value, terminal.text)) == container
        assert ("Archive first" in terminal.text) == archive

    use(scenario)


def test_delete_dialog_opens_before_checking(core, monkeypatch):
    """The dialog opens at once, but deletes nothing until it knows that it can.

    Case: the check takes two seconds, and the name typed meanwhile reaches the main screen,
        where its `x` stops the container.
    Affects: tui.delete_dialogs.DeleteScreen
    How: a check that does not end until the exact name and Enter have been typed.
    """
    release = threading.Event()
    check = core.check_deletable

    def slow(engagement_id):
        release.wait(10)
        return check(engagement_id)

    monkeypatch.setattr(workspaces, "check_deletable", slow)
    core.statuses = [engagement("lab-x", State.RUNNING)]

    async def scenario(terminal):
        await terminal.pilot.press("d", *"lab-x", "enter")
        dialog = terminal.app.screen
        assert isinstance(dialog, DeleteScreen)
        assert dialog.query_one("#confirm").disabled
        assert core.calls == []
        release.set()
        await terminal.settle()
        assert "23 files" in terminal.text
        assert not dialog.query_one("#confirm").disabled
        await terminal.press("enter")
        assert core.calls == [("delete", "lab-x")]

    try:
        use(scenario)
    finally:
        release.set()


def test_check_that_ends_at_once(core, monkeypatch):
    """The result of the check is shown even if it is ready before anything else happens.

    Case: a small workspace is measured before the dialog is drawn, and the TUI closes.
    Affects: tui.delete_dialogs.DeleteScreen
    How: a check without a thread, which answers in the same call that asks for it.
    """

    def check(self):
        self._check_ended(self.Checked(core.check_deletable("lab-demo"), None))

    monkeypatch.setattr(DeleteScreen, "_check", check)

    async def scenario(terminal):
        await terminal.press("d")
        assert "23 files, 4.1 MB" in terminal.text

    use(scenario)


@pytest.mark.parametrize("error", [None, HdockError("too late")])
def test_check_that_ends_after_closing_the_dialog(core, monkeypatch, error):
    """If the dialog is closed before the check ends, its result is ignored.

    Case: the error of a check that no longer matters closes the dialog opened afterwards.
    Affects: tui.delete_dialogs.DeleteScreen
    How: a check that ends after Esc, with an error or without it, with the creation dialog open.
    """
    release = threading.Event()

    core.check_error = error
    check = core.check_deletable

    def slow(engagement_id):
        release.wait(10)
        return check(engagement_id)

    monkeypatch.setattr(workspaces, "check_deletable", slow)

    async def scenario(terminal):
        await terminal.pilot.press("d", "escape", "n")
        release.set()
        await terminal.settle()
        assert isinstance(terminal.app.screen, NewScreen)
        assert "too late" not in terminal.text

    try:
        use(scenario)
    finally:
        release.set()


def test_what_cannot_be_deleted_says_why(core):
    """If `core` refuses, its whole message is shown, and nothing is deleted.

    Case: the dialog stays with "…" for ever, without saying that there are locked files.
    Affects: tui.delete_dialogs.DeleteScreen, tui.flows
    How: a refusal with the commands that fix it.
    """
    core.check_error = HdockError("There are files your user cannot delete:\n  chmod -R u+rwX /w")

    async def scenario(terminal):
        await terminal.press("d")
        assert isinstance(terminal.app.screen, ErrorScreen)
        assert "chmod -R u+rwX /w" in terminal.text
        await terminal.press("escape")
        assert terminal.app.screen is terminal.main
        assert core.calls == []

    use(scenario)


@pytest.mark.parametrize(
    "status",
    [
        engagement("lab-web", State.NO_WORKSPACE),
        replace(engagement("lab-web", State.NO_WORKSPACE), foreign=True),
        replace(engagement("lab-web", State.STOPPED), mismatched=True),
        replace(engagement("lab-web", State.RUNNING), mismatched=True),
    ],
)
def test_data_of_others_is_never_deleted(core, status):
    """If the directory is missing or is not the container's, only the container is deleted.

    Case: the files of another engagement, or of the user, are deleted with the container.
    Affects: tui.detail.only_container, tui.flows.Flows.delete
    How: each case; Enter, Esc, and then accepting.
    """
    core.statuses = [status]

    async def scenario(terminal):
        assert "Delete the container" in terminal.text
        for key in ("enter", "escape"):
            await terminal.press("d", key)
            assert terminal.app.screen is terminal.main
            assert core.calls == []
        await terminal.press("d", "left", "enter")
        assert core.calls == [("remove_container", "lab-web")]
        assert "lab-web: container deleted" in terminal.text

    use(scenario)


def test_archive_shows_where_it_is_and_what_it_lacks(core):
    """After archiving, a dialog shows the path, the digest and what is not in the zip.

    Case: something is deleted because it was archived, and the zip did not have it.
    Affects: tui.flows.Flows.archive, tui.delete_dialogs.ArchivedScreen
    How: a zip that lacks a file with markup in its name and has another one renamed; Enter
        closes and deletes nothing, and the other button asks for the name, without offering to
        archive again.
    """
    core.skipped = ("lab-web/[red]a.sock",)
    core.renamed = (r"lab-web/b\xe9",)

    async def scenario(terminal):
        await terminal.press("j", "a")
        for expected in (
            "/zips/lab-web.zip",
            "9f" * 32,
            "not encrypted",
            "lab-web/[red]a.sock",
            r"lab-web/b\xe9",
        ):
            assert expected in terminal.text
        await terminal.press("enter")
        assert terminal.app.screen is terminal.main
        assert "archiving…" not in terminal.text
        await terminal.press("a")
        await terminal.pilot.click("#yes")
        await terminal.settle()
        assert isinstance(terminal.app.screen, DeleteScreen)
        assert "Archive first" not in terminal.text
        await terminal.press("enter")
        assert [call[0] for call in core.calls] == ["archive", "archive"]

    use(scenario)


def test_archive_first_and_then_delete(core):
    """From the delete dialog it can be archived first, and the name is still needed.

    Case: archiving first deletes at the end without asking, or forgets about deleting.
    Affects: tui.flows, tui.delete_dialogs
    How: with the exact name already typed before choosing to archive.
    """

    async def scenario(terminal):
        await terminal.press("j", "d")
        await terminal.type("lab-web")
        await terminal.pilot.click("#archive")
        await terminal.settle()
        assert isinstance(terminal.app.screen, ArchivedScreen)
        assert core.calls == [("archive", "lab-web")]
        await terminal.press("right", "enter")
        dialog = terminal.app.screen
        assert isinstance(dialog, DeleteScreen)
        assert dialog.query_one("#confirm").disabled
        await terminal.type("lab-web")
        await terminal.press("enter")
        assert core.calls == [("archive", "lab-web"), ("delete", "lab-web")]
        assert "lab-web: deleted" in terminal.text

    use(scenario)


@pytest.mark.parametrize("key", ["a", "d"])
def test_failed_archive_or_deletion_is_shown(core, key):
    """The error is shown whole, and the engagement can be used again.

    Case: the zip fails, and the dialog says that it is archived.
    Affects: tui.flows
    How: a failure in each action; afterwards, the engagement can be started.
    """
    core.action_error = HdockError("No space left.\nThe workspace has not changed.")

    async def scenario(terminal):
        await terminal.press("j", key)
        if key == "d":
            await terminal.type("lab-web")
            await terminal.press("enter")
        assert isinstance(terminal.app.screen, ErrorScreen)
        assert "The workspace has not changed." in terminal.text
        await terminal.press("escape")
        core.action_error = None
        await terminal.press("s")
        assert core.calls[-1] == ("start", "lab-web")

    use(scenario)


def test_quitting_while_archiving_tells_where_it_is(core, monkeypatch, capsys):
    """If the TUI is closed while archiving, the terminal shows the same as the CLI.

    Case: the zip is somewhere, and nobody knows where or what it lacks.
    Affects: tui.actions.Actions.finish, tui.terminal
    How: an archive that takes 0.3 seconds, and quitting meanwhile.
    """
    core.skipped = ("a.sock", "b.sock")
    core.renamed = (r"c\xe9",)
    archive = core.archive

    def slow(engagement_id):
        time.sleep(0.3)
        return archive(engagement_id)

    monkeypatch.setattr(workspaces, "archive", slow)

    async def quit_at_once(pilot):
        terminal = Terminal(pilot.app, pilot)
        await terminal.settle()
        pilot.app._main.query_one("#engagements").select("lab-web")
        pilot.app._main.action_archive()
        pilot.app.exit()

    HdockApp().run(headless=True, size=WIDE, auto_pilot=quit_at_once)
    shown = capsys.readouterr().err
    for expected in (
        "Finishing: archiving lab-web…",
        "Archive: /zips/lab-web.zip",
        "SHA-256: " + "9f" * 32,
        "not encrypted",
        "a.sock, b.sock",
        r"c\xe9",
    ):
        assert expected in shown


def test_dialog_under_another_one_closes_itself(core, builder, monkeypatch):
    """What ends under another dialog closes its own dialog, not the one on top.

    Case: a creation ends while the TUI asks about quitting: the question disappears, `q` stops
        working and "Creating…" stays for ever.
    Affects: tui.dialogs.LateScreen, tui.app
    How: a slow creation during a build, with the question open when it ends.
    """
    release = threading.Event()
    create = core.create

    def slow(*values):
        release.wait(10)
        create(*values)

    monkeypatch.setattr(creation, "create", slow)

    async def scenario(terminal):
        await terminal.press("b", "enter", "n", *"new-lab")
        await terminal.pilot.press("enter", "ctrl+q")
        assert "Quitting cancels it." in terminal.text
        release.set()
        await terminal.settle()
        assert "Quitting cancels it." in terminal.text
        await terminal.press("escape")
        assert terminal.app.screen is terminal.main
        assert terminal.selected == "new-lab"
        await terminal.press("q")
        assert "Quitting cancels it." in terminal.text

    try:
        use(scenario)
    finally:
        release.set()


def test_archive_and_delete_dialogs_fit_the_smallest_terminal(core):
    """With the longest ID and many items out of the zip, the buttons are on the screen.

    Case: at 80x24 the button to keep the engagement is below the edge.
    Affects: tui.delete_dialogs, hdock.tcss
    How: an ID of 40 characters and thirty items of each kind.
    """
    name = "a" * 40
    core.statuses = [engagement(name)]
    core.skipped = tuple("{}/run/{}".format(name, number) for number in range(30))
    core.renamed = core.skipped

    async def scenario(terminal):
        await terminal.press("a")
        assert re.search(r"Close +Delete the engagement", terminal.text)
        assert "9f" * 32 in terminal.text
        await terminal.press("escape", "d")
        assert re.search(r"Delete +Archive first +Keep it", terminal.text)
        assert "─ Delete aaa" in terminal.text

    use(scenario, NARROW)


def listed(terminal):
    """IDs in the list, as shown."""
    return [
        row.key.value for row in terminal.main.query_one("#engagements", DataTable).ordered_rows
    ]


@pytest.mark.parametrize(
    ("typed", "found"),
    [
        ("WEB", ["lab-web"]),
        ("accion", ["old-lab"]),
        ("ACCIÓN", ["old-lab"]),
        ("lab", ["lab-demo", "lab-web", "old-lab"]),
        ("lbw", []),
        ("[", ["lab-demo"]),
        ("Running", ["lab-demo"]),
        ("no cont", ["old-lab"]),
        ("wifi", ["lab-web"]),
    ],
)
def test_filter_looks_in_the_texts_of_the_engagement(core, typed, found):
    """The list keeps the engagements that contain the text, ignoring case and accents.

    Case: a description with an accent cannot be found without typing it, or a state is not found.
    Affects: tui.tables.EngagementsPanel
    How: three engagements with different descriptions, states and modes; one
        description looks like markup.
    """
    core.statuses = [
        engagement("lab-demo", State.RUNNING, "Tests [red]"),
        replace(engagement("lab-web", description=""), modes=("ad", "wifi")),
        engagement("old-lab", State.NO_CONTAINER, "Acción"),
    ]

    async def scenario(terminal):
        await terminal.press("slash")
        await terminal.type(typed)
        assert listed(terminal) == found
        assert "─ Engagements, {} of 3 ─".format(len(found)) in terminal.text
        assert ("No engagements match the filter." in terminal.text) == (not found)
        if not found:
            assert "Enter  " not in terminal.text

    use(scenario)


def test_letters_in_the_filter_are_not_actions(core):
    """What is typed in the filter is only text.

    Case: a filter with an `x` stops a container, or one with a `q` closes the TUI.
    Affects: tui.main_screen, tui.tables.EngagementsPanel
    How: the keys of all the actions, one by one.
    """

    async def scenario(terminal):
        await terminal.press("slash", *"sxadnbclijkqP")
        assert terminal.main.query_one("#filter").value == "sxadnbclijkqP"
        assert terminal.app.screen is terminal.main

    use(scenario)
    assert core.calls == []


def test_filter_stays_until_it_is_removed(core):
    """Enter goes back to the list with the filter on, and Esc removes it from both places.

    Case: the filter cannot be removed, or a refresh loses it or changes the selection.
    Affects: tui.tables.EngagementsPanel
    How: Enter, a refresh with a new engagement before the others, and Esc in the list; then Esc
        in the field, and Enter with the field empty.
    """
    core.statuses = [engagement(name, description="") for name in ("lab-web", "net", "web-two")]

    async def scenario(terminal):
        field = terminal.main.query_one("#filter")
        await terminal.press("slash", *"web", "enter", "j")
        assert terminal.app.focused.id == "engagements"
        assert terminal.selected == "web-two"
        core.statuses.insert(0, engagement("a-web"))
        await terminal.refresh()
        assert listed(terminal) == ["a-web", "lab-web", "web-two"]
        assert terminal.selected == "web-two"
        await terminal.press("escape")
        assert len(listed(terminal)) == 4
        assert terminal.selected == "web-two"
        assert not field.display
        assert "─ Engagements ─" in terminal.text

        await terminal.press("slash", *"net", "escape")
        assert len(listed(terminal)) == 4
        assert terminal.app.focused.id == "engagements"
        await terminal.press("slash", "enter")
        assert not field.display
        assert terminal.app.focused.id == "engagements"

    use(scenario)


@pytest.mark.parametrize(("typed", "kept"), [("demo", False), ("lab", True)])
def test_new_engagement_is_not_hidden_by_the_filter(core, typed, kept):
    """The filter is removed only if it would hide the engagement just created.

    Case: the new engagement is not seen, and Enter opens the shell of another one.
    Affects: tui.tables.EngagementsPanel, tui.main_screen
    How: a creation with a filter that leaves the new one out, and with one that does not.
    """

    async def scenario(terminal):
        await terminal.press("slash", *typed, "enter", "n", *"new-lab", "enter")
        assert terminal.selected == "new-lab"
        assert ("Engagements, " in terminal.text) == kept
        assert terminal.main.query_one("#filter").display == kept

    use(scenario)


@pytest.mark.parametrize("size", [WIDE, (153, 34), NARROW])
def test_filter_and_palette_fit_the_terminal(core, size):
    """In every size the filter is at the end of its panel, and the palette is whole.

    Case: at 80x24 the filter opens under the images, or the last commands are cut.
    Affects: tui.tables, tui.palette, hdock.tcss
    How: `/` with the images in sight if they hide the list, and then the palette.
    """

    async def scenario(terminal):
        assert "/ Filter" in terminal.text
        assert "Shift+P All commands" in terminal.text
        await terminal.press("i", "slash")
        lines = terminal.text.splitlines()
        [position] = [n for n, line in enumerate(lines) if "Filter by ID" in line]
        assert lines[position + 1].startswith("╰")
        assert "lab-web" in terminal.text
        await terminal.press("escape", "P")
        await terminal.shows("│ Quit ")
        assert "│ lab-demo: Open a shell " in terminal.text
        assert terminal.text.splitlines()[-1].rstrip().endswith("q Quit")

    use(scenario, size)


def offered(terminal):
    return [option.prompt.plain for option in terminal.app.screen.query_one(CommandList).options]


async def open_palette(terminal, typed=""):
    await terminal.press("P")
    await terminal.until(lambda: offered(terminal))
    if typed:
        await terminal.type(typed)


GENERAL = ["New engagement", "Build an image", "Filter the engagements", "Quit"]


@pytest.mark.parametrize(
    ("status", "own"),
    [
        (
            engagement("lab", State.RUNNING),
            [
                "Open a shell",
                "Stop, closing its shells",
                "Delete",
                "Delete only the container",
            ],
        ),
        (
            engagement("lab"),
            [
                "Start and open a shell",
                "Start only",
                "Archive to a zip",
                "Delete",
                "Delete only the container",
            ],
        ),
        (
            engagement("lab", State.NO_CONTAINER),
            ["Start and open a shell", "Start only", "Archive to a zip", "Delete"],
        ),
        (engagement("lab", State.NO_WORKSPACE), ["Delete the container"]),
    ],
)
def test_palette_offers_what_can_be_done(core, status, own):
    """The palette has the actions of the selected engagement and the general ones, no others.

    Case: it offers to start what is running, or Textual's own commands.
    Affects: tui.main_screen.MainScreen.commands, tui.detail.commands_for, tui.app
    How: one engagement in each state.
    """
    core.statuses = [status]

    async def scenario(terminal):
        await open_palette(terminal)
        assert offered(terminal) == ["lab: " + text for text in own] + GENERAL

    use(scenario)


def test_palette_follows_the_build_and_the_filter(core, builder):
    """During a build it can be cancelled from the palette, but not started again.

    Case: a second build starts, or `Remove the filter` appears without one.
    Affects: tui.build.BuildPanel.commands, tui.tables
    How: a build under way and a filter without matches; then it is cancelled.
    """

    async def scenario(terminal):
        await terminal.press("b", "enter", "slash", *"zzz", "enter")
        await open_palette(terminal)
        assert offered(terminal) == [
            "New engagement",
            "Hide the output of the build",
            "Cancel the build",
            "Filter the engagements",
            "Remove the filter",
            "Quit",
        ]
        await terminal.type("cancel")
        await terminal.until(lambda: offered(terminal) == ["Cancel the build"])
        await terminal.press("enter")
        await terminal.shows("What it has done so far is lost.")

    use(scenario)


@pytest.mark.parametrize("accepted", [True, False])
def test_only_the_container_is_deleted(core, accepted):
    """The palette deletes the container after asking, and never the data.

    Case: the data is deleted with the container, or without asking.
    Affects: tui.flows.Flows.delete_container, tui.detail.commands_for
    How: the command, and then its button or Esc.
    """

    async def scenario(terminal):
        await open_palette(terminal, "only cont")
        await terminal.until(lambda: len(offered(terminal)) == 1)
        await terminal.press("enter")
        await terminal.shows("No directory is touched.")
        assert core.calls == []
        if accepted:
            terminal.app.screen.query_one("#yes").press()
            await terminal.settle()
            assert core.calls == [("remove_container", "lab-demo")]
            assert "no container" in terminal.text
        else:
            await terminal.press("escape")
            assert core.calls == []

    use(scenario)


def test_command_is_not_used_on_another_engagement(core):
    """If the selected engagement goes away with the palette open, its command does nothing.

    Case: a read that ends late changes the selection, and another container is stopped.
    Affects: tui.main_screen.MainScreen.run_command
    How: the command is taken, and the selection changes before running it.
    """

    async def scenario(terminal):
        [stop] = [command for command in terminal.main.commands() if command.action == "stop"]
        core.statuses = [engagement("lab-web", State.RUNNING)]
        await terminal.refresh()
        await terminal.main.run_command(stop)
        await terminal.settle()

    use(scenario)
    assert core.calls == []


def test_palette_does_not_open_over_a_dialog(core):
    """With a dialog open, `P` is only a letter.

    Case: a command of the main screen opens a second dialog on top of the first.
    Affects: tui.app.HdockApp.action_command_palette
    How: `P` in the creation dialog, which has a text field, and in the build one.
    """

    async def scenario(terminal):
        await terminal.press("n", "P")
        assert isinstance(terminal.app.screen, NewScreen)
        assert terminal.app.screen.query_one("#id").value == "P"
        await terminal.press("escape", "b", "P")
        assert isinstance(terminal.app.screen, BuildScreen)

    use(scenario)


def test_manual_has_the_keys_of_the_tui():
    """Every key of the main screen is in the manual, and the manual has no others.

    Case: a key changes and the manual keeps the old one.
    Affects: docs/usage.md, tui.main_screen
    How: the bindings against the first column of the table of keys.
    """
    names = {"slash": "/", "escape": "Esc"}
    keys = {names.get(binding.key, binding.key) for binding in MainScreen.BINDINGS}
    # These belong to Textual and to the tables.
    keys |= {"Enter", "Tab", "j", "k", "Shift+P", "Ctrl+Q"}
    manual = Path(__file__).parents[2] / "docs" / "usage.md"
    section = manual.read_text(encoding="utf-8").partition("## 9. The terminal interface")[2]
    section = section.partition("\n## ")[0]
    rows = [line.split("|")[1] for line in section.splitlines() if line.startswith("| `")]
    assert {key for row in rows for key in re.findall("`(.+?)`", row)} == keys
