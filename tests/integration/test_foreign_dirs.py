"""What hdock did not create is left alone, and each container goes with its workspace."""

import json
import shutil
import subprocess
import sys

import pytest

from hdock.core import containers, creation, markers
from hdock.core.process import Result


def read_marker(workspace):
    return json.loads((workspace / ".hdock").read_text(encoding="utf-8"))


def change_uuid(workspace):
    """As if the directory were another engagement's with the same name."""
    content = dict(read_marker(workspace), uuid="3f2b8c1e-0000-4000-8000-000000000001")
    (workspace / ".hdock").chmod(0o600)
    (workspace / ".hdock").write_text(json.dumps(content), encoding="utf-8")


@pytest.fixture
def interactive(cli, monkeypatch):
    """hdock in a terminal, for `shell` too."""

    def run(*args):
        monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
        return cli(*args, answers="lab-one\n" * 3, terminal=True)

    return run


@pytest.mark.parametrize("command", [["ls"], ["ls", "-s"]])
def test_foreign_folders_do_not_hide_the_workspaces(cli, podman, lab, command):
    """With foreign directories, listings show the rest and warn about them (R20).

    Case: a backup with uppercase letters in its name hides every workspace.
    Affects: core.inventory.list_all, core.workspaces.list_all, cli.main
    How: directories with valid and invalid names, a loose file and a hidden directory.
    """
    for name in ("Old-notes", "backup", ".create-abc"):
        (lab.parent / name).mkdir()
    (lab.parent / "loose.txt").touch()
    podman.calls.clear()
    result = cli(*command)
    assert result.code == 0
    assert [line.split()[0] for line in result.out.splitlines()[1:]] == ["lab-one"]
    warnings = result.err.splitlines()
    assert len(warnings) == 2
    assert "Old-notes" in warnings[0]
    assert "backup" in warnings[1]
    assert podman.commands() == ["ps"]


def test_foreign_folders_are_shown_without_engagements(cli, podman, workspaces):
    """The warning shows even if there are no engagements.

    Case: the user is told there are no engagements and never learns about the directory.
    Affects: cli.ls
    How: a single directory, without a marker.
    """
    (workspaces / "backup").mkdir(parents=True)
    result = cli("ls")
    assert result.code == 0
    assert "backup" in result.err


def test_prune_never_offers_foreign_folders(interactive, podman, lab, snapshot):
    """`prune` does not mention what is not hdock's.

    Case: the user confirms everything they see and loses a backup.
    Affects: core.workspaces.list_all, cli.prune
    How: a foreign directory and a workspace without a container, which does get deleted.
    """
    podman.containers.clear()
    backup = lab.parent / "backup"
    backup.mkdir()
    (backup / "note.txt").write_text("data", encoding="utf-8")
    before = snapshot(backup)
    result = interactive("prune")
    assert "Deleted: 1. Kept: 0." in result.out
    assert "backup" not in result.out + result.err
    assert snapshot(backup) == before


@pytest.mark.parametrize("container", [False, True])
@pytest.mark.parametrize(
    "command",
    [
        ["start", "lab-one"],
        ["shell", "lab-one"],
        ["create", "lab-one", "--modes", "light"],
        ["rm", "lab-one", "--data"],
        ["archive", "lab-one"],
    ],
)
def test_foreign_folder_is_refused(interactive, podman, lab, snapshot, command, container):
    """No command uses or deletes a foreign directory, and the error says which one and why.

    Case: a directory hdock did not create is deleted or worked on.
    Affects: core.inventory, core.engagements, core.workspaces
    How: workspace without its marker, with and without a container.
    """
    (lab / ".hdock").unlink()
    if not container:
        podman.containers.clear()
    before = snapshot(lab)
    result = interactive(*command)
    assert result.code == 1
    assert str(lab) in result.err
    assert "has no marker" in result.err
    assert "--data" not in result.err
    assert snapshot(lab) == before
    assert podman.shell_environment is None


@pytest.mark.parametrize("command", [["stop"], ["rm", "--yes"]])
def test_foreign_folder_alone_is_not_an_engagement(cli, podman, lab, command):
    """Without a container, `stop` and `rm` do not accept a foreign directory either.

    Case: `rm` answers that all is well about something that is not an engagement.
    Affects: core.engagements.stop, core.engagements.remove_container
    How: workspace without a marker or a container.
    """
    (lab / ".hdock").unlink()
    podman.containers.clear()
    result = cli(command[0], "lab-one", *command[1:])
    assert result.code == 1
    assert "has no marker" in result.err


@pytest.mark.parametrize("problem", ["foreign", "other uuid", "no label"])
@pytest.mark.parametrize(("command", "failure"), [("stop", False), ("stop", True), ("rm", False)])
def test_container_of_another_folder_can_be_removed(
    cli, podman, lab, snapshot, problem, command, failure
):
    """`stop` and `rm` work without writing to a directory that is not the container's.

    Case: the container stays forever, or hdock writes to another engagement's data.
    Affects: core.engagements.stop, core.engagements.remove_container
    How: container running with a foreign directory, with another uuid or without the label;
        also when Podman fails.
    """
    container = podman.container("lab-one")
    container["State"] = "running"
    if problem == "foreign":
        (lab / ".hdock").unlink()
    elif problem == "other uuid":
        change_uuid(lab)
    else:
        del container["Labels"]["io.hdock.workspace-uuid"]
    if failure:
        podman.failures[command] = Result(125, "", "Error: reason from Podman")
    before = snapshot(lab)
    args = [command, "lab-one"]
    if command == "rm":
        args.append("--yes")
    result = cli(*args)
    assert snapshot(lab) == before
    if failure:
        assert result.code == 1
        assert "reason from Podman" in result.err
        return
    assert result.code == 0
    assert "is not logged" in result.err
    if command == "rm":
        assert podman.container("lab-one") is None
    else:
        assert container["State"] == "exited"


@pytest.mark.parametrize("state", ["created", "running"])
@pytest.mark.parametrize("problem", ["other uuid", "no label"])
def test_container_does_not_use_another_folder(interactive, podman, lab, snapshot, state, problem):
    """A container whose directory belongs to another engagement is not worked with.

    Case: an earlier copy with the same name is extracted and the new evidence gets mixed
        with the old.
    Affects: core.engagements.start, core.engagements.open_shell, cli.ls
    How: directory with the right id and another uuid, or container without the label; both states.
    """
    container = podman.container("lab-one")
    container["State"] = state
    if problem == "other uuid":
        change_uuid(lab)
    else:
        del container["Labels"]["io.hdock.workspace-uuid"]
    before = snapshot(lab)
    for command in ("start", "shell"):
        result = interactive(command, "lab-one")
        assert result.code == 1
        assert "was not created for the directory" in result.err
    assert container["State"] == state
    assert snapshot(lab) == before
    listing = interactive("ls")
    assert listing.code == 0
    assert "hdock:light" in listing.out
    assert "no workspace" not in listing.out
    assert "was not created for the directory" in listing.err


def test_foreign_folder_with_container_is_listed(cli, podman, lab):
    """A container with a foreign directory stays in view.

    Case: the container is forgotten because `ls` ignores the directory with its name.
    Affects: core.inventory.list_all
    How: workspace without a marker, with a container.
    """
    (lab / ".hdock").unlink()
    assert "no workspace" in cli("ls").out


def test_copy_does_not_block_the_original(cli, lab):
    """Copying a workspace under another name does not affect the original.

    Case: making a backup prevents work from going on.
    Affects: core.inventory
    How: full copy next to the original.
    """
    shutil.copytree(lab, lab.parent / "lab-copy")
    listing = cli("ls")
    assert "lab-copy" not in listing.out
    assert "its marker belongs to lab-one" in listing.err
    assert len(listing.err.splitlines()) == 1
    assert cli("start", "lab-one").code == 0


def test_swapped_folders_are_not_used(interactive, podman, lab):
    """If the directories of two engagements are swapped, neither starts.

    Case: work is done in one engagement with the data of another.
    Affects: core.engagements.start, core.engagements.open_shell
    How: the names of the two directories are swapped.
    """
    interactive("create", "lab-two", "--modes", "light")
    other = lab.parent / "lab-two"
    lab.rename(lab.parent / "tmp")
    other.rename(lab)
    (lab.parent / "tmp").rename(other)
    for name in ("lab-one", "lab-two"):
        for command in ("start", "shell"):
            assert interactive(command, name).code == 1
        assert podman.container(name)["State"] == "created"


def test_damaged_metadata_keeps_the_workspace_yours(interactive, podman, lab, isolated_home, clock):
    """With a damaged engagement.yaml, the workspace shows its date and can be archived or deleted.

    Case: a mistake while editing the data leaves a directory hdock can no longer manage.
    Affects: core.inventory.list_all, core.workspaces
    How: broken YAML and no container, created 400 days ago; then, archive and delete.
    """
    clock.advance(days=400)
    podman.containers.clear()
    (lab / "engagement.yaml").write_text("id: [", encoding="utf-8")
    listing = interactive("ls")
    assert "2026-12-22 13:40" in listing.out
    assert "engagement.yaml" in listing.err
    args = ["archive", "lab-one", "--dest", str(isolated_home)]
    result = interactive(*args)
    assert result.code == 0
    assert "Created:     400 days ago" in result.err
    assert not lab.exists()


def test_linked_workspace_can_be_used(cli, lab, isolated_home):
    """A workspace moved to another disk and linked keeps working.

    Case: a large workspace can no longer be used after moving it.
    Affects: core.inventory.list_all, core.engagements.start
    How: the directory is moved out and a link is left in its place.
    """
    moved = isolated_home / "other-disk"
    lab.rename(moved)
    lab.symlink_to(moved)
    listing = cli("ls")
    assert "lab-one" in listing.out
    assert listing.err == ""
    assert cli("start", "lab-one").code == 0


def test_restored_archive_is_recognized(interactive, podman, lab, isolated_home):
    """A zip extracted in its place becomes a workspace again.

    Case: what was archived cannot be used, consulted or deleted again with hdock.
    Affects: core.workspaces.archive, core.inventory.list_all, core.engagements.start
    How: archive and delete, extract with unzip, list and start.
    """
    podman.containers.clear()
    interactive("archive", "lab-one", "--dest", str(isolated_home))
    assert not lab.exists()
    file = next(isolated_home.glob("*.zip"))
    subprocess.run(["unzip", "-q", str(file), "-d", str(lab.parent)], check=True)
    listing = interactive("ls")
    assert "no container" in listing.out
    assert "Warning" not in listing.err
    assert interactive("start", "lab-one").code == 0
    assert podman.container("lab-one")["State"] == "running"


@pytest.mark.parametrize(
    ("module", "step"),
    [(creation, "_fill_workspace"), (markers, "write"), (containers, "create")],
)
def test_failure_at_any_step_leaves_nothing(
    cli, podman, image, workspaces, monkeypatch, module, step
):
    """If `create` fails at any step, nothing is left, not even the marker.

    Case: a half-made directory is left that hdock recognizes as its own.
    Affects: core.creation.create
    How: disk full at the end of each step.
    """
    original = getattr(module, step)

    def fail(*args):
        original(*args)
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(module, step, fail)
    assert cli("create", "lab-one", "--modes", "light").code == 1
    assert list(workspaces.iterdir()) == []
    assert podman.containers == []
