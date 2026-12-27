"""Finishing an engagement: `ls -s`, `rm --data`, `archive` and `prune`."""

import json
import shutil

import pytest

from hdock.core import paths, workspaces
from hdock.core.process import Result

RM = ("rm", "lab-one", "--data")


@pytest.fixture
def archive(isolated_home):
    """The `archive` command, with the destination given."""
    return ("archive", "lab-one", "--dest", str(isolated_home))


def results():
    lines = paths.workspaces_log().read_text(encoding="utf-8").splitlines()
    return [json.loads(line)["result"] for line in lines]


def test_size_is_only_measured_when_asked(cli, podman, lab, monkeypatch):
    """`ls -s` adds size and last change; `ls` does not even compute them (R33).

    Case: `ls` takes seconds with large workspaces, or an engagement without a directory breaks -s.
    Affects: cli.ls, core.workspaces.describe
    How: one engagement with a 5 MB file and one without a directory; without -s, walking fails.
    """
    (lab / "evidence/capture.bin").write_bytes(bytes(5_000_000))
    cli("create", "lab-two", "--modes", "light")
    shutil.rmtree(lab.parent / "lab-two")
    podman.calls.clear()
    for option in ("-s", "--size"):
        result = cli("ls", option)
        header, first, second = result.out.splitlines()
        assert result.code == 0
        assert header.split()[-3:] == ["SIZE", "LAST", "CHANGE"]
        assert second.split()[-2:] == ["-", "-"]
        assert "5.0 MB" in first
        assert "ago" in first
    assert podman.commands() == ["ps", "ps"]

    monkeypatch.setattr(workspaces, "_walk", lambda path: pytest.fail("ls walks the files"))
    assert "SIZE" not in cli("ls").out


@pytest.mark.parametrize(
    ("count", "hint"),
    [(0, None), (1, "1 engagement without"), (2, "2 engagements without")],
)
def test_list_suggests_prune(cli, podman, lab, count, hint):
    """`ls` reminds how many engagements no longer have a container, without cluttering the table.

    Case: finished engagements pile up, the hint ends up in a redirected file, or it only offers to
        delete what can still be used.
    Affects: cli.ls
    How: none, one and two engagements without a container.
    """
    cli("create", "lab-two", "--modes", "light")
    for name in ("lab-one", "lab-two")[:count]:
        cli("rm", name, "--yes")
    result = cli("ls")
    assert "prune" not in result.out
    if hint is None:
        assert result.err == ""
    else:
        assert hint in result.err
        assert result.err.index("hdock start") < result.err.index("hdock prune")
        assert "hdock prune" in result.err


@pytest.mark.parametrize("container", [False, True])
@pytest.mark.parametrize("command", ["rm", "prune", "archive"])
@pytest.mark.parametrize(
    "answer", ["", "y", "yes", "lab-on", "LAB-ONE", " lab-one", "lab-one ", "lab-one"]
)
def test_only_the_exact_name_deletes(
    cli, podman, lab, archive, snapshot, command, container, answer
):
    """The data is only deleted if the exact name is typed (R34).

    Case: a `y` typed without looking deletes the evidence of an engagement.
    Affects: cli.rm, cli.prune, cli.archive
    How: similar answers and the right one in all three commands, with and without a container.
    """
    if not container:
        podman.containers.clear()
    args = {"rm": RM, "prune": ("prune",), "archive": archive}[command]
    answers = answer + "\n"
    if command == "archive" and container:
        answers = "y\n" + answers
    before = snapshot(lab)
    result = cli(*args, answers=answers, terminal=True)
    offered = command != "prune" or not container
    assert ("type its name" in result.err) == offered
    if offered and answer == "lab-one":
        assert result.code == 0
        assert not lab.exists()
        assert podman.container("lab-one") is None
        assert cli("create", "lab-one", "--modes", "light").code == 0
        return
    assert result.code == int(command == "rm")
    assert snapshot(lab) == before
    assert (podman.container("lab-one") is not None) == container


@pytest.mark.parametrize("answers", ["n\nlab-one\n", "\nlab-one\n", "lab-one\nlab-one\n"])
def test_archive_asks_first_about_the_container(cli, podman, lab, archive, isolated_home, answers):
    """With a container, `archive` only asks for the name after a yes.

    Case: typing the name out of habit also deletes a container the user wanted to keep.
    Affects: cli.archive
    How: no, Enter and the name as the first answer, with the name ready as the second.
    """
    result = cli(*archive, answers=answers, terminal=True)
    assert result.code == 0
    assert "type its name" not in result.err
    assert "The engagement is kept" in result.out
    assert len(list(isolated_home.glob("*.zip"))) == 1
    assert lab.is_dir()
    assert podman.container("lab-one") is not None


def test_running_engagement_is_not_archived(cli, podman, lab, archive, isolated_home):
    """With the container running, nothing is archived and deleting is not offered.

    Case: the zip mixes files from before and after a change.
    Affects: core.workspaces.archive, cli.archive
    How: container running and both answers ready.
    """
    podman.container("lab-one")["State"] = "running"
    result = cli(*archive, answers="y\nlab-one\n", terminal=True)
    assert result.code == 1
    assert "hdock stop lab-one" in result.err
    assert list(isolated_home.glob("*.zip")) == []
    assert lab.is_dir()


def test_archive_without_a_terminal_keeps_everything(cli, podman, lab, archive):
    """Without a terminal, `archive` saves the zip and neither asks nor deletes.

    Case: a scheduled backup deletes the engagement on receiving the name through a pipe.
    Affects: cli.archive
    How: without a container and with the name in the input.
    """
    podman.containers.clear()
    result = cli(*archive, answers="lab-one\n")
    assert result.code == 0
    assert "type its name" not in result.err
    assert lab.is_dir()


@pytest.mark.parametrize("args", [RM, ("prune",), (*RM, "--yes")])
def test_deletion_cannot_skip_the_confirmation(cli, podman, lab, args):
    """Without a terminal, or with --yes, no data is deleted.

    Case: a script deletes engagements without anyone confirming it.
    Affects: cli.rm, cli.prune
    How: the name arrives through a pipe; with --yes, from a terminal.
    """
    if "--yes" not in args:
        podman.containers.clear()
    podman.calls.clear()
    result = cli(*args, answers="lab-one\n", terminal="--yes" in args)
    assert result.code == 2
    assert "Error: " in result.err
    assert podman.calls == []
    assert lab.is_dir()


@pytest.mark.parametrize("state", ["exited", "running"])
def test_loss_is_explained_before_asking(cli, podman, lab, state):
    """Before typing the name, the user sees which container is deleted too.

    Case: a running engagement is deleted in the belief that only the directory was left.
    Affects: cli.rm
    How: container stopped and running; what is written before the question is checked.
    """
    podman.container("lab-one")["State"] = state
    text = cli(*RM, answers="\n", terminal=True).err.partition("type its name")[0]
    assert {"exited": "stopped", "running": "running"}[state] in text
    assert "outside /workspace" in text
    assert str(lab) in text


def test_engagement_without_folder_only_loses_its_container(cli, podman, lab):
    """Without a directory, `rm --data` deletes the container with the usual confirmation.

    Case: the container cannot be deleted because there is no data to confirm.
    Affects: cli.rm, core.workspaces.check_deletable
    How: directory deleted by hand; the first answer is no.
    """
    shutil.rmtree(lab)
    assert cli(*RM, answers="n\n", terminal=True).code == 1
    assert podman.container("lab-one") is not None
    result = cli(*RM, answers="y\n", terminal=True)
    assert result.code == 0
    assert "has no directory" in result.err
    assert podman.container("lab-one") is None


@pytest.mark.parametrize("problem", ["foreign", "link", "other uuid", "permissions"])
def test_undeletable_data_keeps_the_container_too(
    cli, podman, lab, archive, isolated_home, problem
):
    """If the directory cannot be deleted, `rm --data` does not ask or touch the container.

    Case: the container is deleted and the data stays, or another engagement's data is deleted.
    Affects: core.workspaces.check_deletable, cli.rm, cli.archive
    How: directory without a marker, linked, with another container or with locked files.
    """
    if problem == "foreign":
        (lab / ".hdock").unlink()
    elif problem == "link":
        moved = isolated_home / "other-disk"
        lab.rename(moved)
        lab.symlink_to(moved)
    elif problem == "other uuid":
        podman.container("lab-one")["Labels"]["io.hdock.workspace-uuid"] = "other"
    else:
        (lab / "evidence").chmod(0o500)
    result = cli(*RM, answers="lab-one\n", terminal=True)
    assert result.code == 1
    assert "type its name" not in result.err
    assert lab.is_dir()
    assert podman.container("lab-one") is not None
    if problem == "other uuid":
        result = cli(*archive, answers="y\nlab-one\n", terminal=True)
        assert result.code == 0
        assert "was not created for the directory" in result.err
        assert lab.is_dir()


@pytest.mark.parametrize("failure", ["log", "container", "directory"])
def test_failed_deletion_stops_there(cli, podman, lab, workspaces, monkeypatch, failure):
    """First it is logged, then the container goes and lastly the data; a failure stops there.

    Case: the data is lost and a useless container is left, with no record of anything.
    Affects: core.workspaces.delete
    How: each of the three steps fails.
    """
    if failure == "log":
        paths.workspaces_log().mkdir()
    elif failure == "container":
        podman.failures["rm"] = Result(125, "", "Error: reason from Podman")
    else:

        def fail(path):
            raise OSError(5, "Input/output error")

        monkeypatch.setattr(shutil, "rmtree", fail)
    result = cli(*RM, answers="lab-one\n", terminal=True)
    assert result.code == 1
    assert (podman.container("lab-one") is None) == (failure == "directory")
    assert lab.is_dir() == (failure != "directory")
    if failure == "log":
        assert "no record of it" in result.err
        return
    assert results() == ["ok", "error"]
    if failure == "container":
        assert "reason from Podman" in result.err
        assert "the data was not touched" in result.err
    else:
        assert "The container was deleted" in result.err
        assert str(next(workspaces.iterdir())) in result.err


def test_prune_starts_with_the_oldest(cli, podman, lab, clock):
    """`prune` offers the oldest engagement first.

    Case: the recent ones have to be gone through to reach the ones to discard.
    Affects: core.workspaces.list_all, cli.prune
    How: a newer one whose name comes first in alphabetical order.
    """
    clock.advance(days=30)
    cli("create", "lab-new", "--modes", "light")
    podman.containers.clear()
    result = cli("prune", answers="\n\n", terminal=True)
    assert result.err.index("lab-one") < result.err.index("lab-new")
    assert "Created:     30 days ago" in result.err
