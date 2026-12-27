"""Files of the workspace, when the container has changed what is there."""

import os

import pytest

from hdock.core import confined
from hdock.core.errors import HdockError

ACTIONS = {
    "append": lambda workspace: confined.append(workspace, "logs/scope/file", b"new"),
    "replace": lambda workspace: confined.replace(workspace, "logs/scope/file", b"new"),
    "read": lambda workspace: confined.read(workspace, "logs/scope/file", 100),
    "exists": lambda workspace: confined.exists(workspace, "logs/scope/file"),
    "make_directory": lambda workspace: confined.make_directory(workspace, "logs/scope"),
    "check_directory": lambda workspace: confined.check_directory(workspace, "logs/scope"),
}


@pytest.fixture
def workspace(tmp_path):
    (tmp_path / "workspace/logs/scope").mkdir(parents=True)
    (tmp_path / "outside/scope").mkdir(parents=True)
    (tmp_path / "outside/file").write_bytes(b"mine")
    (tmp_path / "outside/scope/file").write_bytes(b"mine")
    return tmp_path / "workspace"


@pytest.mark.parametrize("action", ACTIONS)
@pytest.mark.parametrize("level", ["logs", "logs/scope"])
def test_directory_changed_for_a_link_is_not_followed(workspace, action, level):
    """With a link instead of a directory, nothing outside is read or written.

    Case: from the container, `logs` is linked to a directory of the user's, and hdock writes in it.
    Affects: core.confined
    How: each directory changed for a link to another with the same files; the error names it.
    """
    outside = workspace.parent / "outside"
    changed = workspace / level
    changed.rename(workspace / "old")
    if level == "logs":
        changed.symlink_to(outside)
    else:
        changed.symlink_to(outside / "scope")
    with pytest.raises(HdockError, match="is a link") as caught:
        ACTIONS[action](workspace)
    assert str(changed) in str(caught.value)
    assert sorted(path.name for path in outside.rglob("*")) == ["file", "file", "scope"]
    assert (outside / "scope/file").read_bytes() == b"mine"


def test_link_with_the_name_of_the_file_is_not_followed(workspace):
    """A link in the place of the file is rejected, or replaced when writing it whole.

    Case: `management.log` is linked to a file of the user's, which grows with each action.
    Affects: core.confined.append, core.confined.replace, core.confined.read
    How: a link to a file outside, with the three operations.
    """
    outside = workspace.parent / "outside/file"
    file = workspace / "logs/scope/file"
    file.symlink_to(outside)
    for action in ("append", "read"):
        with pytest.raises(HdockError, match="is a link"):
            ACTIONS[action](workspace)
    ACTIONS["replace"](workspace)
    assert not file.is_symlink()
    assert (file.read_bytes(), outside.read_bytes()) == (b"new", b"mine")


@pytest.mark.parametrize("action", ["append", "read"])
def test_pipe_does_not_block(workspace, action):
    """A pipe instead of a file is an error, not an endless wait.

    Case: `hdock stop` hangs because of what there is in the workspace.
    Affects: core.confined.append, core.confined.read
    How: a pipe that nobody else has open.
    """
    os.mkfifo(workspace / "logs/scope/file")
    with pytest.raises(HdockError):
        ACTIONS[action](workspace)


def test_failed_replacement_keeps_the_previous_file(workspace, monkeypatch):
    """If writing fails, the previous contents stay and nothing else is left.

    Case: with the disk full, the copy of a scope is left cut off with a valid name.
    Affects: core.confined.replace
    How: an existing file and a write that fails.
    """
    file = workspace / "logs/scope/file"
    file.write_bytes(b"old")

    def fail(descriptor, content):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(confined, "_write", fail)
    with pytest.raises(HdockError, match="No space left"):
        confined.replace(workspace, "logs/scope/file", b"new")
    assert [path.name for path in file.parent.iterdir()] == ["file"]
    assert file.read_bytes() == b"old"


def test_file_too_large_is_not_read(workspace):
    """A file over the limit is an error.

    Case: from the container, a huge log fills the memory of the machine.
    Affects: core.confined.read
    How: a file one byte over the limit.
    """
    (workspace / "logs/scope/file").write_bytes(b"x" * 101)
    with pytest.raises(HdockError, match="too large"):
        ACTIONS["read"](workspace)
