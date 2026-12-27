"""What each command does after the logs are deleted from inside the container."""

import shutil
from pathlib import Path

import pytest

from hdock.core.process import Result


@pytest.fixture
def running(cli, lab):
    """`lab-one`, running. Returns its workspace."""
    assert cli("start", "lab-one").code == 0
    return lab


@pytest.fixture
def actions(lab, journal_of):
    return lambda: [entry["action"] for entry in journal_of(lab)]


@pytest.mark.parametrize("args", [("stop",), ("rm", "--yes")])
def test_action_is_done_and_logged(cli, podman, running, actions, args):
    """`stop` and `rm` succeed, warn that the logs were missing and are logged after that.

    Case: the container stops, but the command fails and a script tries again.
    Affects: core.engagements.stop, core.engagements.remove_container, core.journal.restore
    How: each one on a running container, without logs/.
    """
    shutil.rmtree(running / "logs")
    result = cli(args[0], "lab-one", *args[1:])
    assert result.code == 0
    assert result.err.count("part of the logs was missing") == 1
    assert actions() == ["logs_restored", args[0]]


def test_failed_action_also_tells_about_the_logs(cli, podman, running, actions):
    """If Podman fails, both the failure and the missing logs are told and logged.

    Case: the only warning about the lost logs is hidden behind another error.
    Affects: core.engagements.stop, core.journal.restore
    How: `podman stop` fails without logs/.
    """
    shutil.rmtree(running / "logs")
    podman.failures["stop"] = Result(125, "", "Error: reason from Podman")
    result = cli("stop", "lab-one")
    assert result.code == 1
    assert "reason from Podman" in result.err
    assert "part of the logs was missing" in result.err
    assert actions() == ["logs_restored", "stop"]


@pytest.mark.parametrize("answer", ["The logs were deleted\n", "\n"])
def test_start_asks_about_the_scope_first(cli, podman, running, actions, answer):
    """Without its log, the scope has to be explained before starting, and only then is it restored.

    Case: the engagement can never be started again, cancelling hides that the logs are gone, or
        the user is told about a change by hand that nobody made.
    Affects: cli.start, core.engagements.start, core.engagements.record_scope
    How: a stopped container without logs/, with a reason and with an empty one.
    """
    cli("stop", "lab-one")
    shutil.rmtree(running / "logs")
    result = cli("start", "lab-one", answers=answer, terminal=True)
    assert "no version of the scope is recorded" in result.err
    assert "changed by hand" not in result.err
    if answer.strip():
        assert result.code == 0
        assert result.err.count("part of the logs was missing") == 1
        assert actions() == ["logs_restored", "scope", "start"]
        assert podman.container("lab-one")["State"] == "running"
    else:
        assert result.code == 1
        assert not (running / "logs").exists()
        assert podman.container("lab-one")["State"] == "exited"


def test_command_of_the_error_makes_it_work_again(cli, running, actions):
    """Without a terminal, `start` refuses, and the command it shows is enough.

    Case: from the TUI or a script there is no way out.
    Affects: core.engagements.UnrecordedScopeError, core.engagements.record_scope, cli.scope
    How: `start` without logs/, the command and `start` again.
    """
    shutil.rmtree(running / "logs")
    result = cli("start", "lab-one")
    assert result.code == 1
    assert "no version of the scope is recorded" in result.err
    assert "hdock scope lab-one --reason" in result.err
    assert not (running / "logs").exists()
    result = cli("scope", "lab-one", "--reason", "The logs were deleted")
    assert result.code == 0
    assert "part of the logs was missing" in result.err
    result = cli("start", "lab-one")
    assert (result.code, result.err) == (0, "")


def test_change_after_losing_the_log_needs_a_reason(cli, running):
    """An engagement whose log was lost counts as started.

    Case: by deleting the log, the next targets are added without explaining them.
    Affects: core.scope_versions.find_change
    How: the scope recorded after deleting logs/, and changed by hand with it still running.
    """
    shutil.rmtree(running / "logs")
    cli("scope", "lab-one", "--reason", "The logs were deleted")
    with (running / "scope.yaml").open("a", encoding="utf-8") as file:
        file.write("# More\n")
    assert cli("start", "lab-one").code == 1


@pytest.mark.parametrize("state", ["running", "exited"])
def test_missing_history_needs_no_reason(cli, podman, running, actions, state):
    """If only the history is missing, `start` creates it again without asking.

    Case: the shell cannot log any command, and nothing brings the directory back.
    Affects: core.engagements.start
    How: without logs/history/, with the container running and stopped.
    """
    podman.container("lab-one")["State"] = state
    before = len(actions())
    shutil.rmtree(running / "logs/history")
    result = cli("start", "lab-one")
    assert result.code == 0
    assert result.err.count("part of the logs was missing") == 1
    assert (running / "logs/history").is_dir()
    assert actions()[before] == "logs_restored"


def test_logs_deleted_during_the_shell_are_told_at_the_end(
    cli, podman, monkeypatch, running, actions
):
    """On leaving the shell, the user is told that the logs were deleted.

    Case: the session has no record, and nobody finds out until writing the report.
    Affects: core.engagements.open_shell, cli.shell
    How: logs/ is deleted with the shell already open.
    """

    def delete_logs():
        if podman.calls[-1][2][1:] == ["zsh"]:
            shutil.rmtree(running / "logs")

    podman.before["exec"] = delete_logs
    monkeypatch.setattr("sys.stdout.isatty", lambda: True, raising=False)
    result = cli("shell", "lab-one", terminal=True)
    assert result.code == 0
    assert result.err.count("part of the logs was missing") == 1
    assert actions() == ["logs_restored", "shell_close"]


def test_edited_scope_is_saved_without_logs(cli, podman, monkeypatch, tmp_path, running, actions):
    """`scope --edit` also creates the logs again, and says so.

    Case: the change is written in the editor and lost, because there is nowhere to record it.
    Affects: core.scope_draft.Draft.save, cli.scope
    How: an editor that adds a comment, without logs/.
    """

    def edit(args):
        with Path(args[-1]).open("a", encoding="utf-8") as file:
            file.write("# More\n")
        return Result(0, "", "")

    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("EDITOR", "ed")
    podman.programs["ed"] = edit
    shutil.rmtree(running / "logs")
    result = cli("scope", "lab-one", "--edit", answers="y\nMore\n", terminal=True)
    assert result.code == 0
    assert result.err.count("part of the logs was missing") == 1
    assert (running / "scope.yaml").read_text(encoding="utf-8").endswith("# More\n")
    assert actions() == ["logs_restored", "scope"]


def test_showing_the_scope_creates_nothing(cli, running, snapshot):
    """`hdock scope` works without logs, and leaves everything as it was.

    Case: looking at the scope fails, or hides that the logs were deleted.
    Affects: core.engagements.scope_status, cli.scope
    How: without logs/, comparing the whole workspace.
    """
    shutil.rmtree(running / "logs")
    before = snapshot(running)
    result = cli("scope", "lab-one")
    assert result.code == 0
    assert "no version of the scope is recorded" in result.err
    assert snapshot(running) == before


def test_new_engagement_has_lost_nothing(lab, actions):
    """Creating an engagement does not say that its logs were missing.

    Case: every log begins with a loss that never happened, and the real ones go unnoticed.
    Affects: core.engagements.create
    How: a new lab.
    """
    assert actions() == ["create", "scope"]
