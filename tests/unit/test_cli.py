import sys

import pytest

from hdock.core import images
from hdock.core.errors import HdockError, HostError, JournalError, UsageError
from hdock.core.process import Result
from hdock.tui.app import HdockApp


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (HdockError("reason"), 1),
        (JournalError("reason"), 1),
        (UsageError("reason"), 2),
        (HostError("reason"), 3),
        (RuntimeError("reason"), 1),
        (KeyboardInterrupt(), 130),
    ],
)
def test_errors_become_exit_codes(cli, monkeypatch, error, code):
    """Each error exits with its code and a message, without a Python traceback.

    Case: a script cannot tell a failure from misuse, or the user sees a traceback.
    Affects: cli.main
    How: simulated `core` that raises each error; the unexpected one is handled too.
    """

    def fail():
        raise error

    monkeypatch.setattr(images, "list_all", fail)
    result = cli("images")
    assert result.code == code
    assert result.out == ""
    assert "Traceback" not in result.err
    if code != 130:
        assert "reason" in result.err


def test_debug_shows_the_traceback(cli, podman):
    """With --debug, the place where it failed is shown.

    Case: there is no way to investigate an error because the traceback never shows.
    Affects: cli.main
    How: an engagement that does not exist, with the global option.
    """
    assert "Traceback" in cli("--debug", "start", "lab-one").err


def test_build_result_can_be_redirected(cli, podman, clock):
    """The result goes to stdout and the progress, summarized, to stderr.

    Case: `hdock build light > file` saves the progress or loses the tag, or apt's output
        buries the steps.
    Affects: cli.build
    How: build with the fake Podman, with and without --verbose.
    """
    result = cli("build", "light")
    assert result.code == 0
    assert "hdock:light-2026.12.22\n" in result.out
    assert "create ID --modes light" in result.out
    assert "Installing packages" in result.err
    assert "Unpacking" not in result.err
    assert "Unpacking" in cli("build", "light", "--verbose").err


def test_failed_build_shows_its_last_lines(cli, podman):
    """If the build fails, apt's error is shown even without --verbose.

    Case: it only says that it failed, and the build has to be repeated to find out why.
    Affects: cli.build
    How: the fake Podman fails on build with an apt message.
    """
    podman.failures["build"] = Result(100, "", "E: Unable to locate package foo")
    result = cli("build", "light")
    assert result.code == 1
    assert "Unable to locate package foo" in result.err


def test_build_steps_are_shown_as_they_happen(cli, podman, capsys):
    """Each step is shown when it starts, not at the end of the build.

    Case: the screen stays empty for several minutes and seems frozen.
    Affects: cli.build, core.images.build
    How: on reaching the build command, the download step must already have been written.
    """
    seen = []
    podman.before["build"] = lambda: seen.append(capsys.readouterr().err)
    cli("build", "light")
    assert "Downloading Kali" in seen[0]


def test_images_are_listed_newest_first(cli, podman):
    """`images` only shows usable images, newest first.

    Case: an old image is chosen for being the first, or one that `create` does not accept.
    Affects: core.images.list_all, cli.list_images
    How: two of hdock's out of order, one untagged and one without labels.
    """
    podman.add_image(["hdock:old"], built_at="2026-12-20T10:00:00+01:00")
    podman.add_image(["hdock:new"], built_at="2026-12-22T10:00:00+01:00")
    podman.add_image([])
    podman.add_image(["hdock:foreign"], labels=None)
    rows = cli("images").out.splitlines()[1:]
    assert [row.split()[0] for row in rows] == ["hdock:new", "hdock:old"]


@pytest.mark.parametrize(
    ("command", "suggestion"), [("images", "hdock build"), ("ls", "hdock create")]
)
def test_empty_lists_suggest_the_next_step(cli, podman, command, suggestion):
    """With nothing to list, the user is told how to start.

    Case: on first use, an empty table or an error is shown and it is unclear how to go on.
    Affects: cli.list_images, cli.ls
    How: Podman without images or containers.
    """
    result = cli(command)
    assert result.code == 0
    assert suggestion in result.out


COMMANDS = {
    "Setup": ["setup", "build", "images"],
    "Daily use": ["create", "start", "shell", "stop", "edit", "scope", "ls", "path", "tui"],
    "Closing and cleanup": ["archive", "rm", "prune"],
}


def test_help_groups_the_commands(cli):
    """`hdock --help` shows each command in its group.

    Case: a new command is left out of the groups, or ends up in the wrong one.
    Affects: cli.main
    How: the boxes of the help are read.
    """
    groups = {}
    for line in cli("--help").out.splitlines():
        if line.startswith("╭─"):
            title = line.strip("╭╮─ ")
            groups[title] = []
        elif line.startswith("│ ") and line[2] != " ":
            groups[title].append(line.split()[1])
    del groups["Options"]
    assert groups == COMMANDS


@pytest.mark.parametrize("command", [name for names in COMMANDS.values() for name in names])
def test_every_command_has_an_example(cli, command):
    """The help of each command includes at least one example, on its own line.

    Case: the help does not make clear how to write the command, or runs all examples together.
    Affects: cli.main
    How: `--help` of each command.
    """
    lines = [line.strip() for line in cli(command, "--help").out.splitlines()]
    examples = lines[max(lines.index(x) for x in lines if x in ("Example:", "Examples:")) :]
    assert any(line.startswith("hdock " + command) for line in examples)
    assert not any(line.count("hdock ") > 1 for line in examples)


def test_tui_needs_a_terminal(cli, monkeypatch):
    """Without a terminal, `hdock tui` is an incorrect use.

    Case: in a script, the interface fills the output with control sequences.
    Affects: cli.tui
    How: with the input redirected; the interface must not start.
    """
    monkeypatch.setattr(HdockApp, "run", lambda self: pytest.fail("It started"))
    result = cli("tui")
    assert result.code == 2
    assert "terminal" in result.err


def test_tui_exits_with_the_code_of_the_interface(cli, monkeypatch):
    """`hdock tui` exits with the code the interface closed with.

    Case: the host is not ready and the command ends as if everything were fine.
    Affects: cli.tui
    How: an interface that closes with 3.
    """
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(HdockApp, "run", lambda self: self.exit(return_code=3))
    assert cli("tui", terminal=True).code == 3
