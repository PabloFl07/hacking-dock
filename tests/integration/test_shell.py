import shutil
import sys

import pytest

from hdock.core.process import Result


@pytest.fixture
def shell(cli, monkeypatch):
    """Runs `hdock shell lab-one` in a terminal, or with stdin or stdout redirected."""

    def run(stdin=True, stdout=True):
        monkeypatch.setattr(sys.stdout, "isatty", lambda: stdout, raising=False)
        return cli("shell", "lab-one", terminal=stdin)

    return run


def test_session_is_recorded_with_the_id_seen_inside(shell, podman, lab, journal_of):
    """The session is logged on opening and closing with the identifier the container sees.

    Case: the logged commands cannot be linked to any session.
    Affects: core.engagements.open_shell, core.podman.open_shell
    How: shell with the container stopped; the log and HDOCK_SESSION are compared. The shell
        exits with 127, which is the code of its last command and not a failure.
    """
    podman.shell_exit_code = 127
    result = shell()
    entries = journal_of(lab)
    session = podman.shell_environment["HDOCK_SESSION"]
    assert result.code == 0
    assert session.startswith("20261222T134005-")
    assert [entry["action"] for entry in entries] == [
        "create",
        "scope",
        "start",
        "shell_open",
        "shell_close",
    ]
    assert [entry["detail"] for entry in entries[3:]] == [{"session": session}] * 2
    assert podman.container("lab-one")["State"] == "running"


def test_podman_does_not_take_keys_from_the_shell(shell, podman, lab):
    """Ctrl+P and Ctrl+Q reach zsh and do not detach the session.

    Case: Ctrl+P Ctrl+Q logs the session as closed with zsh still open.
    Affects: core.podman.open_shell
    How: the detach keys Podman receives are checked: none.
    """
    shell()
    opened = [options for name, options, values in podman.calls if values[1:] == ["zsh"]]
    assert ("--detach-keys", "") in opened[0]


@pytest.mark.parametrize("redirected", ["stdin", "stdout"])
def test_shell_needs_a_terminal(shell, podman, lab, redirected):
    """Without a terminal, the shell is not opened and the container is not started.

    Case: a script leaves containers running and empty sessions in the log.
    Affects: cli.shell
    How: input and output redirected, one at a time.
    """
    assert shell(**{redirected: False}).code == 2
    assert podman.container("lab-one")["State"] == "created"
    assert "exec" not in podman.commands()


@pytest.mark.parametrize("problem", ["log", "engagement.yaml", "workspace"])
def test_unsafe_engagement_does_not_open_a_shell(shell, podman, lab, problem):
    """A shell that cannot be logged, or of a damaged engagement, is not opened.

    Case: a whole session is worked without leaving a trace.
    Affects: core.engagements.open_shell
    How: container running and management.log turned into a directory, engagement.yaml
        broken or workspace deleted.
    """
    podman.container("lab-one")["State"] = "running"
    if problem == "log":
        (lab / "logs/management.log").unlink()
        (lab / "logs/management.log").mkdir()
    elif problem == "engagement.yaml":
        (lab / "engagement.yaml").write_text("id: [", encoding="utf-8")
    else:
        shutil.rmtree(lab)
    assert shell().code == 1
    assert podman.shell_environment is None


def test_unrecorded_close_is_reported(shell, podman, lab):
    """If the log stops working during the session, the user is told on exit.

    Case: the end of the session is missing and it looks like a power cut.
    Affects: core.engagements.open_shell
    How: management.log becomes a directory once the session is already open.
    """
    log = lab / "logs/management.log"

    def break_log():
        if podman.calls[-1][2][1:] == ["zsh"]:
            log.unlink()
            log.mkdir()

    podman.before["exec"] = break_log
    result = shell()
    assert podman.shell_environment is not None
    assert result.code == 1
    assert "shell_close" in result.err


def test_unreachable_container_is_a_recorded_failure(shell, podman, lab, journal_of):
    """If the container cannot be entered, the reason is shown and logged.

    Case: the command exits with 0 without having opened anything.
    Affects: core.engagements.open_shell, core.podman.knows_terminal
    How: the fake Podman fails with 125 on any exec.
    """
    podman.failures["exec"] = Result(125, "", "Error: reason from Podman")
    result = shell()
    last = journal_of(lab)[-1]
    assert result.code == 1
    assert "reason from Podman" in result.err
    assert (last["action"], last["result"]) == ("shell_open", "error")


def test_cut_session_is_not_a_normal_exit(shell, podman, lab, journal_of):
    """If the container stops with the shell open, the user is told it was cut off.

    Case: the user thinks they left on their own and the container is still running.
    Affects: core.engagements.open_shell, cli.shell
    How: the container stops while the shell is closing.
    """

    def stop_after_opening():
        if podman.shell_environment is not None:
            podman.container("lab-one")["State"] = "exited"

    podman.before["ps"] = stop_after_opening
    result = shell()
    assert result.code == 0
    assert "was cut off" in result.err
    assert "is still running" not in result.out
    assert journal_of(lab)[-1]["action"] == "shell_close"


@pytest.mark.parametrize(
    ("terminal", "expected"),
    [
        ("tmux-256color", "tmux-256color"),
        ("xterm-kitty", "xterm-256color"),
        ("", "xterm-256color"),
    ],
)
def test_terminal_is_one_the_container_knows(shell, podman, lab, monkeypatch, terminal, expected):
    """The shell gets the host's terminal type, or another if the container does not know it.

    Case: with kitty, the arrow keys and backspace write strange characters.
    Affects: core.engagements.open_shell
    How: known, unknown and empty TERM; COLORTERM is passed as is.
    """
    monkeypatch.setenv("TERM", terminal)
    monkeypatch.setenv("COLORTERM", "truecolor")
    shell()
    assert podman.shell_environment["TERM"] == expected
    assert podman.shell_environment["COLORTERM"] == "truecolor"
