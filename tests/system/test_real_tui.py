"""The TUI in a simulated terminal, with real Podman."""

import fcntl
import struct
import subprocess
import termios
from pathlib import Path

import pytest
from real_podman import IMAGE_LABEL, Shell, podman, read_actions, wait_until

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
def tui(real, tmp_path):
    # An editor that needs the terminal: what is typed in it is added to the file.
    editor = tmp_path / "my editor"
    editor.write_text(
        '#!/bin/sh\necho "Add a line:"\nread -r line </dev/tty && echo "$line" >>"$1"\n'
    )
    editor.chmod(0o700)
    real.env["EDITOR"] = "'{}'".format(editor)
    real.env.pop("VISUAL", None)
    workspace = real.create("lab-one")
    opened = RealTui(real._command(["tui"]), real.env, workspace)
    real._terminals.append(opened)
    opened.resize(120, 34)
    opened.expect("lab-one")
    return opened


def test_shell_from_the_tui(tui):
    """The shell opens from the TUI, and on closing it the TUI comes back with its new size.

    Case: Textual keeps the keyboard, or after the shell the screen stays blank or cut.
    Affects: tui.terminal.open_shell, core.engagements.open_shell
    How: Enter, two commands, one of them the size seen inside, with a change of the window
        in between; then a stop and `q` twice.
    """
    tui.expect("Start and open a shell")
    tui.send("\r")
    wait_until(lambda: "shell_open" in read_actions(tui.workspace), "the shell to open", 30)
    assert tui.run("true") == 0
    tui.resize(80, 24)
    assert tui.run("stty size > /workspace/size") == 0
    assert (tui.workspace / "size").read_text(encoding="utf-8") == "24 80\n"
    # The TUI comes back with the state from before the shell, and refreshes it.
    tui.expect_new("Stop and close", lambda: tui.send("exit\r"))
    # Only the narrow layout has this key.
    assert "i Images" in tui.text
    tui.expect_new("lab-one: stopped", lambda: tui.send("x"))
    tui.send("qq")
    assert tui.wait() == 0
    assert read_actions(tui.workspace) == [
        "create",
        "scope",
        "start",
        "shell_open",
        "shell_close",
        "stop",
    ]


def test_quitting_does_not_leave_an_action_halfway(tui):
    """If the TUI is closed while something starts, it finishes and is logged.

    Case: the container ends up running and there is no record of it.
    Affects: tui.app, tui.main_screen
    How: `s` and `q` twice in the same write.
    """
    tui.expect("Start only")
    tui.send("sqq")
    assert tui.wait() == 0
    assert "Finishing: starting lab-one" in tui.text
    assert read_actions(tui.workspace) == ["create", "scope", "start"]


def builds_under_way():
    """Podman processes that are building a test image."""
    listed = subprocess.run(["ps", "-eo", "args"], capture_output=True, text=True, check=True)
    return [
        line
        for line in listed.stdout.splitlines()
        if "podman build" in line and IMAGE_LABEL in line
    ]


def working_containers():
    """The ones that `podman build` creates, which are not in the normal list."""
    listed = podman("ps", "--all", "--external", "--format", "{{.ID}} {{.Names}}").stdout
    return {line.split()[0] for line in listed.splitlines() if "-working-container" in line}


def remove_working_containers(before):
    """Only the new ones: the user may have others."""

    def remove():
        for container in working_containers() - before:
            podman("rm", "--force", container)

    return remove


def start_build(tui):
    tui.expect("Start and open a shell")
    tui.send("b")
    tui.expect("Downloads today's versions")
    tui.send("\r")
    # The packages are being downloaded: there is a lot left.
    tui.expect("Get:1", 120)
    assert len(builds_under_way()) == 1


@pytest.mark.parametrize("way", ["cancel", "quit"])
def test_real_build_is_stopped(tui, way, request):
    """A build goes on during a shell, and cancelling it or quitting stops Podman.

    Case: the TUI says that it was cancelled, and Podman goes on or leaves half an image.
    Affects: tui.build, tui.main_screen, core.process.stream
    How: a real build, stopped while it downloads packages; in one case after opening a shell.
        Podman leaves its working container, as with Ctrl+C in the CLI: it is deleted here.
    """
    before = podman("images", "--all", "--quiet").stdout
    request.addfinalizer(remove_working_containers(working_containers()))
    start_build(tui)
    if way == "cancel":
        tui.send("\r")
        wait_until(lambda: "shell_open" in read_actions(tui.workspace), "the shell to open", 30)
        assert tui.run("sleep 1") == 0
        tui.expect_new("Stop and close", lambda: tui.send("exit\r"))
        assert len(builds_under_way()) == 1
        tui.expect_new("What it has done so far", lambda: tui.send("c"))
        # To the left of the button that has the focus.
        tui.send("\x1b[D")
        tui.expect_new("Cancelled after", lambda: tui.send("\r"))
        assert builds_under_way() == []
        tui.send("qq")
    else:
        tui.expect_new("Quitting cancels it", lambda: tui.send("q"))
        tui.send("\x1b[D")
        tui.send("\r")
    assert tui.wait() == 0
    assert ("Stopping the build" in tui.text) == (way == "quit")
    assert builds_under_way() == []
    assert podman("images", "--all", "--quiet").stdout == before


def test_real_engagement_is_deleted(tui, real):
    """Deleting a running engagement from the TUI leaves neither its container nor its files.

    Case: Podman does not delete a running container, and the files are lost without it.
    Affects: tui.main_screen, core.workspaces.delete
    How: `s`, `d` and the name; the name is typed at once, before the check ends.
    """
    tui.expect("Start only")
    # Until its new state is read, the row does not accept another action.
    tui.expect_new("Stop and close", lambda: tui.send("s"))
    tui.expect_new("Type lab-one", lambda: tui.send("d"))
    tui.send("lab-one")
    # What would be lost: until it is known, it cannot be deleted.
    tui.expect(" files, ")
    tui.expect_new("lab-one: deleted", lambda: tui.send("\r"))
    assert not tui.workspace.exists()
    assert real.container("lab-one") is None
    tui.send("qq")
    assert tui.wait() == 0


def test_shell_from_the_palette(tui):
    """The shell also opens from the palette, and the TUI comes back without it.

    Case: the palette keeps the screen or the keyboard while the shell is open.
    Affects: tui.palette, tui.main_screen
    How: `P`, part of the name of the command and Enter; then `exit`.
    """
    tui.expect("Start and open a shell")
    tui.expect_new("New engagement", lambda: tui.send("P"))
    tui.expect_new("lab-one: Start and open", lambda: tui.send("open"))
    tui.send("\r")
    wait_until(lambda: "shell_open" in read_actions(tui.workspace), "the shell to open", 30)
    assert tui.run("true") == 0
    tui.expect_new("Stop and close", lambda: tui.send("exit\r"))
    tui.send("qq")
    assert tui.wait() == 0


def test_scope_is_edited_from_the_tui(tui, real):
    """The editor gets the terminal, and what is saved in the TUI is what starts.

    Case: Textual keeps the keyboard and what is typed in the editor reaches the TUI, or the copy
        is left behind.
    Affects: tui.terminal.edit, tui.preparation, core.scope_draft
    How: the scope of a new engagement with an editor that reads from the terminal; then another
        change by hand, whose reason is asked on opening a shell, which opens.
    """
    # The real one: Podman uses it too.
    runtime = Path(real.env["XDG_RUNTIME_DIR"])
    before = set(runtime.glob("hdock-*"))
    file = tui.workspace / "scope.yaml"
    tui.expect_new("Restrictions:", lambda: tui.send("p"))
    # Only then does the terminal belong to the editor.
    tui.expect_new("Add a line:", lambda: tui.send("e"))
    assert set(runtime.glob("hdock-*")) - before
    tui.expect_new("+# With q and x", lambda: tui.send("# With q and x\r"))
    tui.expect_new("scope saved", lambda: tui.send("\r"))
    assert set(runtime.glob("hdock-*")) <= before
    assert file.read_text(encoding="utf-8").endswith("# With q and x\n")
    tui.expect_new("Start only", lambda: tui.send("\x1b"))
    # Once it is shown as running, and not only told, it takes more actions.
    tui.expect_new("Stop and close", lambda: tui.send("s"))

    with file.open("a", encoding="utf-8") as scope:
        scope.write("# By hand\n")
    tui.expect_new("+# By hand", lambda: tui.send("\r"))
    tui.send("Agreed\r")
    wait_until(lambda: "shell_open" in read_actions(tui.workspace), "the shell to open", 30)
    assert tui.run("true") == 0
    tui.expect_new("Stop and close", lambda: tui.send("exit\r"))
    tui.send("qq")
    assert tui.wait() == 0
    assert read_actions(tui.workspace) == [
        "create",
        "scope",
        "scope",
        "start",
        "scope",
        "shell_open",
        "shell_close",
    ]


@pytest.mark.parametrize("moment", ["editor", "dialog"])
def test_closing_the_window_leaves_no_copy(tui, real, moment):
    """Closing the window while the scope is edited from the TUI deletes the private copy.

    Case: the scope of a client stays in memory until the session is closed.
    Affects: core.drafts.private_copy, tui.preparation
    How: the terminal is closed with the editor open, and with the changes still to be accepted.
    """
    runtime = Path(real.env["XDG_RUNTIME_DIR"])
    before = set(runtime.glob("hdock-*"))
    tui.expect_new("Restrictions:", lambda: tui.send("p"))
    tui.expect_new("Add a line:", lambda: tui.send("e"))
    if moment == "dialog":
        tui.expect_new("+# Mine", lambda: tui.send("# Mine\r"))
    assert set(runtime.glob("hdock-*")) - before
    tui.hang_up()
    wait_until(lambda: set(runtime.glob("hdock-*")) <= before, "the copy to be deleted")
    assert "# Mine" not in (tui.workspace / "scope.yaml").read_text(encoding="utf-8")


def test_tui_comes_back_if_the_editor_fails(tui):
    """If the editor cannot be used, the TUI takes the terminal back and says why.

    Case: the user is left in the terminal, without the TUI and without a shell.
    Affects: tui.preparation.Preparation._edit_until_valid
    How: an editor that is no longer there; then the TUI is closed from the keyboard.
    """
    (tui.workspace.parent.parent / "my editor").unlink()
    tui.expect_new("Restrictions:", lambda: tui.send("p"))
    tui.expect_new("Cannot run", lambda: tui.send("e"))
    tui.expect_new("Restrictions:", lambda: tui.send("\r"))
    tui.send("\x11")
    assert tui.wait() == 0


@pytest.mark.parametrize("way", ["ctrl+c", "window"])
def test_build_in_the_terminal_leaves_no_process(real, light_image, way, request):
    """Ctrl+C in `hdock build`, or closing its window, stops Podman.

    Case: Podman is in another session, so it goes on alone and ends up with an image.
    Affects: core.process.stream
    How: a real build that is stopped while it downloads packages. Its working container is left
        by Podman, and is deleted here.
    """
    request.addfinalizer(remove_working_containers(working_containers()))
    build = real.terminal("build", "light", "--verbose")
    build.expect("Get:1", 120)
    assert len(builds_under_way()) == 1
    if way == "ctrl+c":
        build.send("\x03")
        assert build.wait() == 130
        assert builds_under_way() == []
    else:
        build.hang_up()
        wait_until(lambda: not builds_under_way(), "Podman to end", 30)
