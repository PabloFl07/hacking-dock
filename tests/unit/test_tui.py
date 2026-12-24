"""The TUI with a simulated `core`: what is shown and when it is read again."""

import asyncio
import re
import signal
import sys
import threading
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from textual.widgets import DataTable

import hdock.tui
from hdock.core import engagements, images, workspaces
from hdock.core.engagements import ActionResult, Engagement, EngagementStatus, ForeignDir, State
from hdock.core.errors import HdockError, HostError, PodmanError
from hdock.core.images import Image
from hdock.core.workspaces import Workspace
from hdock.tui import main_screen
from hdock.tui.app import HdockApp
from hdock.tui.dialogs import ErrorScreen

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
        # Function that runs in place of the shell.
        self.shell = lambda: True

    def list_engagements(self):
        self.reads += 1
        if self.error is not None:
            raise self.error
        return list(self.statuses)

    def start(self, engagement_id):
        return self._act("start", engagement_id, State.RUNNING)

    def stop(self, engagement_id):
        return self._act("stop", engagement_id, State.STOPPED)

    def open_shell(self, engagement_id, terminal, color_support, on_start):
        self.calls.append(("shell", engagement_id, terminal, color_support))
        running = self.shell()
        self._change(engagement_id, State.RUNNING)
        return running

    def _act(self, name, engagement_id, state):
        self.calls.append((name, engagement_id))
        if self.action_error is not None:
            raise self.action_error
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
    monkeypatch.setattr(engagements, "list_all", fake.list_engagements)
    monkeypatch.setattr(engagements, "foreign_dirs", lambda: list(fake.foreign))
    monkeypatch.setattr(images, "list_all", lambda: list(fake.images))
    monkeypatch.setattr(workspaces, "describe", lambda status: fake.describe(status))
    for name in ("start", "stop", "open_shell"):
        monkeypatch.setattr(engagements, name, getattr(fake, name))
    # Without a terminal, Textual cannot lend it.
    monkeypatch.setattr(HdockApp, "suspend", lambda self: _suspended())
    monkeypatch.setattr(images, "_now", lambda: NOW)
    monkeypatch.setattr(main_screen, "_now", lambda: NOW)
    # The tests refresh by hand.
    monkeypatch.setattr(main_screen, "REFRESH_SECONDS", 3600)
    return fake


class Terminal:
    """The running TUI, as the user sees it."""

    def __init__(self, app, pilot):
        self.app = app
        self.pilot = pilot

    async def settle(self):
        # Reading the data may start a measurement.
        for _ in range(2):
            await self.until(lambda: all(item.reported for item in self.main._actions.values()))
            await self.app.workers.wait_for_complete()
            await self.pilot.pause()

    async def press(self, *keys):
        await self.pilot.press(*keys)
        await self.settle()

    async def until(self, condition):
        """Waits without `settle`, for when there is a thread that does not end yet."""
        async with asyncio.timeout(10):
            while not condition():
                await self.pilot.pause(0.01)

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
    Affects: tui.main_screen, tui.widgets, hdock.tcss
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
    Affects: tui.widgets.Detail, tui.main_screen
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
    Affects: tui.main_screen
    How: images around midnight, one of them in another time zone, at a fixed time.
    """
    core.images = [built("light", built_at)]

    async def scenario(terminal):
        assert expected in terminal.text

    use(scenario)


def test_empty_lists_say_so(core):
    """With nothing to show, each panel says it.

    Case: on first use the screen is blank and seems to be still loading.
    Affects: tui.widgets.ListPanel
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
    Affects: tui.widgets.Detail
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
    Affects: tui.widgets.Table.fill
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
    Affects: tui.widgets.Table.fill, tui.main_screen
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
    Affects: tui.main_screen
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


def test_slow_measurement_goes_to_its_engagement(core):
    """While an engagement is measured, another can be selected, and the results do not mix.

    Case: the size of a large workspace appears in the detail of another engagement.
    Affects: tui.main_screen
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
    Affects: tui.main_screen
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
        (State.RUNNING, ["Enter  Open a shell", "x      Stop"], ["shell", "stop"]),
        (State.STOPPED, ["Enter  Start and open", "s      Start only"], ["shell", "start"]),
        (State.NO_CONTAINER, [], []),
        (State.NO_WORKSPACE, [], []),
    ],
)
@pytest.mark.parametrize("size", [WIDE, NARROW])
def test_each_state_has_its_actions(core, state, hints, calls, size):
    """In each state only its actions are shown, and the other keys do nothing.

    Case: `s` on an engagement without a container shows an error instead of doing nothing.
    Affects: tui.widgets.ACTIONS, tui.main_screen
    How: every key in each state; the engagement goes back to it before the next key.
    """

    async def scenario(terminal):
        shown = [hint for hint in terminal.main.query("#actions KeyHint") if hint.display]
        assert len(shown) == len(hints)
        for hint in hints:
            assert hint in terminal.text
        for key in ("enter", "s", "x"):
            core.statuses = [engagement("lab-web", state)]
            await terminal.refresh()
            await terminal.press(key)
        assert sorted(call[0] for call in core.calls) == sorted(calls)

    core.statuses = [engagement("lab-web", state)]
    use(scenario, size)


def test_only_enter_opens_the_shell(core):
    """A click on the selected row does not open the shell; Enter does.

    Case: a click to focus the table starts a container that was stopped on purpose.
    Affects: tui.widgets.EngagementsTable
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
    Affects: tui.main_screen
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
    Affects: tui.main_screen
    How: a read takes its data and does not deliver it until the stop has ended.
    """
    release = threading.Event()
    read = core.list_engagements

    def slow():
        statuses = read()
        release.wait(10)
        return statuses

    async def scenario(terminal):
        monkeypatch.setattr(engagements, "list_all", slow)
        terminal.main.reload()
        await terminal.until(lambda: core.reads == 2)
        await terminal.pilot.press("x")
        await terminal.until(lambda: "lab-demo: stopped" in terminal.text)
        monkeypatch.setattr(engagements, "list_all", read)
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
    Affects: tui.main_screen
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
    Affects: tui.main_screen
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
    Affects: tui.main_screen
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


def test_shell_cut_off_is_told(core):
    """If the container stops with the shell open, the user is told.

    Case: the shell disappears without explanation.
    Affects: tui.main_screen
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
    Affects: tui.main_screen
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
    Affects: tui.app, tui.main_screen
    How: `q` during a stop that ends when the message has been written.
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
        await pilot.press("q")

    def write(text):
        printed.append(text)
        release.set()

    monkeypatch.setattr(engagements, "stop", slow)
    monkeypatch.setattr(main_screen, "_write", write)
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
    Affects: tui.app, tui.main_screen, tui.widgets.Detail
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
