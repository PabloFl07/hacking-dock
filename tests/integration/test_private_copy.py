"""The private copy of a file, when the program is ended from outside."""

import os
import signal
import sys

import pytest
from real_podman import Terminal, wait_until

from hdock.core import drafts

SCRIPT = """\
from hdock.core import drafts, process

with drafts.private_copy("scope.yaml", b"targets: []") as copy:
    process.interactive(["sh", "-c", "echo OPEN; sleep 20"])
"""


@pytest.fixture
def edition(isolated_home):
    """An edition that waits for its editor, in a simulated terminal."""
    runtime = isolated_home / "runtime"
    runtime.mkdir(mode=0o700)
    env = {**os.environ, "XDG_RUNTIME_DIR": str(runtime)}
    opened = Terminal([sys.executable, "-c", SCRIPT], env)
    opened.runtime = runtime
    opened.expect("OPEN")
    assert len(list(runtime.iterdir())) == 1
    yield opened
    opened.close()


@pytest.mark.parametrize("ending", [signal.SIGHUP, signal.SIGTERM])
def test_ended_edition_leaves_no_copy(edition, ending):
    """Closing the window or ending the program with the editor open deletes the copy.

    Case: the data of a client stays in memory until the session is closed.
    Affects: core.drafts.private_copy
    How: the terminal is really closed, or SIGTERM is sent; the program still ends by the signal.
    """
    if ending == signal.SIGHUP:
        edition.hang_up()
    else:
        edition._process.terminate()
    assert edition._process.wait(10) == -ending
    wait_until(lambda: not list(edition.runtime.iterdir()), "the copy to be deleted")


def test_signals_are_given_back(isolated_home, monkeypatch):
    """After the edition, the signals do what they did, and an ignored one is never touched.

    Case: with `nohup`, closing the window ends hdock, or a later signal deletes something.
    Affects: core.drafts.private_copy
    How: SIGHUP ignored and SIGTERM as it was, during and after an edition.
    """
    runtime = isolated_home / "runtime"
    runtime.mkdir(mode=0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    before = signal.getsignal(signal.SIGTERM)
    original = signal.signal(signal.SIGHUP, signal.SIG_IGN)
    try:
        with drafts.private_copy("scope.yaml", b""):
            assert signal.getsignal(signal.SIGHUP) == signal.SIG_IGN
            assert signal.getsignal(signal.SIGTERM) != before
        assert signal.getsignal(signal.SIGHUP) == signal.SIG_IGN
        assert signal.getsignal(signal.SIGTERM) == before
    finally:
        signal.signal(signal.SIGHUP, original)
