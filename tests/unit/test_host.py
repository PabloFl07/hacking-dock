import os
import pwd

import pytest

from hdock.core import host
from hdock.core.errors import HdockError, HostError
from hdock.core.host import Status

USER = pwd.getpwuid(os.getuid()).pw_name
UID = str(os.getuid())


def check_ids(subuid, subgid, has_programs=True):
    """Result with that content in both files. `None` means it does not exist."""
    for file, content in ((host.SUBUID_FILE, subuid), (host.SUBGID_FILE, subgid)):
        if content is not None:
            file.write_text(content, encoding="utf-8")
    return host._check_subordinate_ids(has_programs)


def commands(result):
    return [step.command for step in result.fix.steps]


def test_new_range_does_not_overlap_any_other():
    """The range offered starts after all the existing ones.

    Case: two users share ids and one can access the files of the other's containers.
    Affects: core.host._check_subordinate_ids
    How: ranges of other users, the highest only in subgid and followed by a broken line.
    """
    result = check_ids("ana:100000:65536\n", "ana:100000:65536\nluis:300000:1000\nbroken\n")
    assert commands(result) == [
        "sudo usermod --add-subuids 301000-366535 --add-subgids 301000-366535 " + USER,
        "podman system migrate",
    ]
    assert "containers" in result.fix.warning


def test_no_range_is_proposed_if_none_is_left():
    """If there are no ids left, it says so instead of offering an impossible range.

    Case: usermod gets ids above the Linux maximum and leaves the file unusable.
    Affects: core.host._check_subordinate_ids
    How: another user takes up almost to the last 32-bit id.
    """
    result = check_ids("ana:4294900000:60000\n", "")
    assert result.status == Status.MISSING
    assert result.fix is None


@pytest.mark.parametrize(
    ("content", "enough"),
    [
        (USER + ":100000:65536\n", True),
        (UID + ":100000:65536\n", True),
        (USER + ":100000:30000\n" + USER + ":200000:35536\n", True),
        (USER + ":100000:65535\n", False),
        (USER + "x:100000:65536\n", False),
        (None, False),
    ],
)
def test_range_must_be_large_enough(content, enough):
    """The user needs 65536 ids of their own, adding up their ranges.

    Case: with a small range, the build fails halfway with an error that is hard to understand.
    Affects: core.host._check_subordinate_ids
    How: by name, by UID, split up, one too few, of another user and without a file.
    """
    assert (check_ids(content, content).status == Status.OK) == enough


def test_only_the_missing_file_is_changed():
    """If only one range file is missing, that one is created and the other is left alone.

    Case: usermod refuses because /etc/subgid does not exist, or the subuid range is duplicated.
    Affects: core.host._check_subordinate_ids
    How: correct subuid and missing subgid.
    """
    result = check_ids(USER + ":100000:65536\n", None)
    assert commands(result) == [
        "sudo touch {}".format(host.SUBGID_FILE),
        "sudo usermod --add-subgids 165536-231071 " + USER,
        "podman system migrate",
    ]


def test_range_waits_for_the_programs():
    """Without Podman installed, the fix that ends up using it is not offered.

    Case: the range is added and then `podman system migrate` fails because there is no Podman.
    Affects: core.host._check_subordinate_ids
    How: without ranges and without programs.
    """
    result = check_ids("", "", has_programs=False)
    assert result.status == Status.MISSING
    assert result.fix is None


def test_programs_are_not_installed_without_pacman(monkeypatch):
    """On a system without pacman, it says what is missing and offers nothing.

    Case: on another distribution, a command that does not exist is offered.
    Affects: core.host._check_programs
    How: no program available.
    """
    monkeypatch.setattr(host.shutil, "which", lambda name: None)
    result = host._check_programs(["passt"])
    assert result.status == Status.MISSING
    assert "passt" in result.message
    assert result.fix is None


@pytest.mark.parametrize(
    ("visual", "editor", "expected"),
    [
        ("", "code --wait", ["code", "--wait"]),
        ("vim", "nano", ["vim"]),
        (" ", "'/opt/my editor/ed' -x", ["/opt/my editor/ed", "-x"]),
    ],
)
def test_editor_is_the_one_of_the_user(monkeypatch, tmp_path, visual, editor, expected):
    """$VISUAL goes before $EDITOR, and both can have arguments and quotes.

    Case: `code --wait` is looked for as a program with that whole name.
    Affects: core.host.open_editor
    How: both variables, with the program replaced; the file goes last, with its space.
    """
    calls = []

    def interactive(args):
        calls.append(args)
        return 0

    monkeypatch.setenv("VISUAL", visual)
    monkeypatch.setenv("EDITOR", editor)
    monkeypatch.setattr(host.process, "interactive", interactive)
    host.open_editor(tmp_path / "a scope.yaml")
    assert calls == [[*expected, str(tmp_path / "a scope.yaml")]]


@pytest.mark.parametrize(
    ("editor", "reason"),
    [
        ("", "export EDITOR"),
        ("vim 'x", "not well written"),
        ("missing-editor", "Cannot run missing-editor"),
        ("failing", "code 3"),
    ],
)
def test_editor_that_does_not_work_is_explained(monkeypatch, tmp_path, editor, reason):
    """Without an editor, or if it fails, the error says what to fix.

    Case: a typo in $EDITOR sends the user to `hdock setup`, which does not look at it.
    Affects: core.host.open_editor
    How: no editor, an unclosed quote, one that does not exist and one that exits with 3.
    """

    def interactive(args):
        if args[0] == "missing-editor":
            raise HostError("Check the host with: hdock setup")
        return 3

    monkeypatch.setenv("EDITOR", editor)
    monkeypatch.setattr(host.process, "interactive", interactive)
    with pytest.raises(HdockError, match=reason) as caught:
        host.open_editor(tmp_path / "scope.yaml")
    assert "setup" not in str(caught.value)


@pytest.mark.parametrize("exit_code", [0, None])
def test_folder_opens_in_the_file_manager(monkeypatch, tmp_path, exit_code):
    """The file manager receives the directory whole, and it may still be open.

    Case: a space in the path opens another directory, or a window left open is an error.
    Affects: core.host.open_folder
    How: the usual program, which ends well or goes on.
    """
    calls = []

    def launch(args):
        calls.append(args)
        return exit_code

    monkeypatch.setattr(host.process, "launch", launch)
    host.open_folder(tmp_path / "my labs")
    assert calls == [["xdg-open", str(tmp_path / "my labs")]]


@pytest.mark.parametrize(("exit_code", "reason"), [(4, "code 4"), (None, "Cannot run xdg-open")])
def test_file_manager_that_does_not_work_is_explained(monkeypatch, tmp_path, exit_code, reason):
    """If the directory cannot be opened, the message says where it is and how to change it.

    Case: without a desktop, the only advice is to run setup, which does not fix it.
    Affects: core.host.open_folder
    How: a program that exits with 4 and one that does not exist.
    """

    def launch(args):
        if exit_code is None:
            raise HostError("Check the host with: hdock setup")
        return exit_code

    monkeypatch.setattr(host.process, "launch", launch)
    with pytest.raises(HdockError, match=reason) as caught:
        host.open_folder(tmp_path / "lab-one")
    assert str(tmp_path / "lab-one") in str(caught.value)
    assert "file_manager" in str(caught.value)
    assert "setup" not in str(caught.value)
