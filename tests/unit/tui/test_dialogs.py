"""What every dialog shares."""

import threading

from driver import NARROW, use

from hdock.core import creation
from hdock.core.errors import HdockError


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
