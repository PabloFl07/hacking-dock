"""Opening a shell from the TUI, and coming back from it."""

import re
import signal

import pytest
from driver import use

from hdock.core.engagements import ActionResult
from hdock.core.errors import HdockError
from hdock.tui import terminal as terminal_module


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
        assert re.search(r"lab-web +lab +running", terminal.text)
        assert "cut off" not in terminal.text

    use(scenario)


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


def test_engagement_deleted_during_its_shell_leaves_the_screen(core):
    """If the only engagement is gone on coming back from its shell, its detail goes too.

    Case: it is deleted from another terminal, and the TUI still offers to open a shell in it.
    Affects: tui.detail.Detail.show, tui.detail.Detail.forget
    How: a single engagement, which is no longer in the list when its shell ends.
    """
    core.statuses = core.statuses[:1]

    def shell():
        core.statuses = []
        return True

    core.shell = shell

    async def scenario(terminal):
        assert "Open a shell" in terminal.text
        await terminal.press("enter")
        assert terminal.selected is None
        assert "Open a shell" not in terminal.text
        assert "lab-demo" not in terminal.text

    use(scenario)
