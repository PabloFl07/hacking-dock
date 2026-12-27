"""Closing the TUI, whatever it was doing."""

import asyncio
import threading
import time

import pytest
from driver import WIDE, Terminal, use
from fake_core import engagement

from hdock.core import creation, engagements, workspaces
from hdock.core.errors import HdockError, PodmanError
from hdock.core.inventory import State
from hdock.tui import main_screen
from hdock.tui import terminal as terminal_module
from hdock.tui.app import HdockApp
from hdock.tui.build import STEPS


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
