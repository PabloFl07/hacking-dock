"""Opening the directory of an engagement in the file manager."""

import threading
import time

import pytest
from driver import use

from hdock.core import inventory
from hdock.core.errors import HdockError


def test_folder_is_opened_without_stopping_anything(core):
    """The directory of the selected engagement opens, and the TUI goes on meanwhile.

    Case: the interface freezes until the file manager is closed, or the engagement stays busy.
    Affects: tui.flows.Flows.open_folder, tui.main_screen
    How: a file manager that does not answer; the engagement is stopped before it does.
    """
    answer = threading.Event()
    core.file_manager = lambda: answer.wait(20)

    async def scenario(terminal):
        await terminal.press("o")
        await terminal.until(lambda: core.opened == ["/w/lab-demo"])
        assert "lab-demo: opening its folder" in terminal.text
        await terminal.press("x")
        assert core.calls == [("stop", "lab-demo")]

    try:
        use(scenario)
    finally:
        answer.set()


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (HdockError("Cannot run nautilus"), "Cannot run nautilus"),
        (RuntimeError("odd"), "Unexpected error"),
    ],
)
@pytest.mark.parametrize("step", ["check", "open"])
def test_folder_that_does_not_open_says_why(core, monkeypatch, step, error, reason):
    """If the directory cannot be opened, a dialog says it, and the TUI goes on.

    Case: the key does nothing, or the traceback of a thread breaks the screen.
    Affects: tui.flows.Flows.open_folder, tui.main_screen
    How: the check of the directory or the file manager fails, with and without a message.
    """

    def fail(*args):
        raise error

    if step == "check":
        monkeypatch.setattr(inventory, "workspace_path", fail)
    else:
        core.file_manager = fail

    async def scenario(terminal):
        await terminal.press("o")
        await terminal.shows(reason)
        await terminal.press("escape")
        assert "Open its folder" in terminal.text

    use(scenario)


def test_holding_the_key_opens_one_window(core):
    """The directory is not opened again while it is being opened. Others can be.

    Case: holding `o` down opens thirty windows.
    Affects: tui.flows.Flows.open_folder
    How: three times in a row on one engagement and once on another, before the first opens.
    """
    answer = threading.Event()
    core.file_manager = lambda: answer.wait(20)

    async def scenario(terminal):
        await terminal.press("o", "o", "o", "j", "o")
        await terminal.until(lambda: len(core.opened) > 1)
        assert sorted(core.opened) == ["/w/lab-demo", "/w/lab-web"]
        answer.set()

        async def open_again():
            await terminal.press("k", "o")
            return len(core.opened) == 3

        while not await open_again():
            await terminal.pilot.pause(0.01)

    try:
        use(scenario)
    finally:
        answer.set()


def test_quitting_does_not_wait_for_the_file_manager(core):
    """The TUI closes at once, even if the file manager has not opened yet.

    Case: `q` right after `o` leaves the terminal blocked.
    Affects: tui.flows.Flows.open_folder, tui.app
    How: it is closed with a file manager that does not answer, which fails later.
    """
    answer = threading.Event()

    def fail_later():
        answer.wait(20)
        raise HdockError("too late")

    core.file_manager = fail_later

    async def scenario(terminal):
        await terminal.press("o")
        await terminal.until(lambda: core.opened)

    start = time.monotonic()
    try:
        use(scenario)
        assert time.monotonic() - start < 10
    finally:
        answer.set()
