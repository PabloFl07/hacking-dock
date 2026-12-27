"""Starting and stopping: what is shown meanwhile, and how it ends."""

import re
import threading

import pytest
from driver import NARROW, use

from hdock.core import engagements, inventory
from hdock.core.engagements import ActionResult
from hdock.core.errors import PodmanError
from hdock.core.readiness import UnrecordedScopeError
from hdock.core.scope_versions import Change
from hdock.tui.dialogs import ErrorScreen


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
