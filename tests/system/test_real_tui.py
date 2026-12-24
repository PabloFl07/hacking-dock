"""The TUI in a simulated terminal, with real Podman."""

import fcntl
import struct
import termios

import pytest
from real_podman import Shell, read_actions, wait_until

pytestmark = [pytest.mark.podman, pytest.mark.usefixtures("light_image")]


class RealTui(Shell):
    """The TUI, which is also a shell when one is open."""

    def resize(self, columns, rows):
        fcntl.ioctl(self._master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, columns, 0, 0))

    def expect_new(self, text, action):
        """Does something and waits for that text, not counting what was there before."""
        before = len(self.text)
        action()
        wait_until(lambda: text in self.text[before:], "{!r} to appear".format(text), 30)


@pytest.fixture
def tui(real):
    workspace = real.create("lab-one")
    opened = RealTui(real._command(["tui"]), real.env, workspace)
    real._terminals.append(opened)
    opened.resize(120, 34)
    opened.expect("lab-one")
    return opened


def test_shell_from_the_tui(tui):
    """The shell opens from the TUI, and on closing it the TUI comes back with its new size.

    Case: Textual keeps the keyboard, or after the shell the screen stays blank or cut.
    Affects: tui.main_screen, core.engagements.open_shell
    How: Enter, two commands, one of them the size seen inside, with a change of the window
        in between; then a stop and `q`.
    """
    tui.expect("Start and open a shell")
    tui.send("\r")
    wait_until(lambda: "shell_open" in read_actions(tui.workspace), "the shell to open", 30)
    assert tui.run("true") == 0
    tui.resize(80, 24)
    assert tui.run("stty size > /workspace/size") == 0
    assert (tui.workspace / "size").read_text(encoding="utf-8") == "24 80\n"
    # The TUI comes back with the state from before the shell, and refreshes it.
    tui.expect_new("Stop, closing its", lambda: tui.send("exit\r"))
    # Only the narrow layout has this key.
    assert "i Images" in tui.text
    tui.expect_new("lab-one: stopped", lambda: tui.send("x"))
    tui.send("q")
    assert tui.wait() == 0
    assert read_actions(tui.workspace) == ["create", "start", "shell_open", "shell_close", "stop"]


def test_quitting_does_not_leave_an_action_halfway(tui):
    """If the TUI is closed while something starts, it finishes and is logged.

    Case: the container ends up running and there is no record of it.
    Affects: tui.app, tui.main_screen
    How: `s` and `q` in the same write.
    """
    tui.expect("Start only")
    tui.send("sq")
    assert tui.wait() == 0
    assert "Finishing: starting lab-one" in tui.text
    assert read_actions(tui.workspace) == ["create", "start"]
