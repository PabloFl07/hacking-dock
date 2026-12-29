"""When the data is read and measured again, and what happens if it fails."""

import asyncio
import re
import threading
from datetime import timedelta
from pathlib import Path

from driver import WIDE, Terminal, use
from fake_core import engagement

from hdock.core.errors import HdockError, HostError, PodmanError
from hdock.core.inventory import ForeignDir, State
from hdock.core.workspaces import Leftover, Workspace
from hdock.tui import main_screen
from hdock.tui.app import HdockApp
from hdock.tui.dialogs import ErrorScreen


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
    How: a directory with markup in its name, a zip half written, and a second refresh.
    """
    core.foreign = [ForeignDir(Path("/w/[red]backup"), "it has no marker")]
    core.leftovers = [Leftover(Path("/z/[b]x.partial"), "archive", 5, timedelta(hours=1))]

    async def scenario(terminal):
        assert "[red]backup is not an hdock workspace" in terminal.text
        assert "/z/[b]x.partial was left behind" in terminal.text
        assert "hdock prune" in terminal.text
        await terminal.refresh()
        assert len(terminal.app._notifications) == 2

    use(scenario)
