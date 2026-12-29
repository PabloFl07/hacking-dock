"""What an archive or a deletion that was cut short leaves behind, and getting rid of it."""

import json
import os
import signal
import subprocess
import sys
from datetime import datetime, timedelta

import pytest

from hdock.core import paths, workspaces

# Runs the operation in a process of its own, which dies in the middle without cleaning up.
KILLED = """\
import os, shutil, signal, sys
from hdock.core import process, workspaces, zips

def die(*args):
    os.kill(os.getpid(), signal.SIGKILL)

process.run = lambda args: process.Result(0, "[]", "")
zips._add_file = die
shutil.rmtree = lambda path: (os.unlink(path / "engagement.yaml"), die())
getattr(workspaces, sys.argv[1])("lab-one")
"""


@pytest.fixture
def late(clock):
    """Moves the clock past the time in which something may still be under way."""

    def move(minutes=11):
        clock.now = datetime.now().astimezone() + timedelta(minutes=minutes)

    return move


@pytest.fixture
def interrupted(podman, lab, isolated_home):
    """Kills an operation halfway. Returns what it left behind."""
    podman.containers.clear()
    downloads = isolated_home / "Downloads"
    downloads.mkdir()
    config = paths.config_file()
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text('archive_dir = "{}"\n'.format(downloads), encoding="utf-8")

    def interrupt(action):
        ended = subprocess.run([sys.executable, "-c", KILLED, action], env=dict(os.environ))
        assert ended.returncode == -signal.SIGKILL
        if action == "archive":
            [left] = downloads.iterdir()
        else:
            [left] = lab.parent.iterdir()
        return left

    return interrupt


def results():
    lines = paths.workspaces_log().read_text(encoding="utf-8").splitlines()
    return [(entry["action"], entry["result"]) for entry in map(json.loads, lines)]


@pytest.mark.parametrize(
    ("action", "origin", "ending"),
    [("archive", "archive", []), ("delete", "deletion", [("delete", "ok")])],
)
def test_killed_operation_can_be_cleaned_up(cli, interrupted, late, action, origin, ending):
    """What a killed operation leaves is announced, and `prune` deletes it if it is accepted.

    Case: an unencrypted zip with data of a client stays hidden in Downloads for months.
    Affects: core.workspaces.leftovers, core.workspaces.delete_leftover, cli.prune, cli.ls
    How: SIGKILL while the zip is written and while the files are deleted; it is refused once.
        The deletion ends then, so its end is logged.
    """
    left = interrupted(action)
    assert results() == [(action, "started")]
    assert "left behind" not in cli("ls").err
    late()
    assert str(left) in cli("ls").err
    [found] = workspaces.leftovers()
    assert (found.path, found.origin) == (left, origin)

    # When archiving, the engagement is still there and it is asked about first.
    keep = "\n" * (action == "archive")
    result = cli("prune", answers=keep + "\n", terminal=True)
    assert "Leftovers deleted: 0. Kept: 1." in result.out
    assert left.exists()
    result = cli("prune", answers=keep + "y\n", terminal=True)
    assert "interrupted " + origin in result.err
    assert "Leftovers deleted: 1. Kept: 0." in result.out
    assert not left.exists()
    assert results() == [(action, "started"), *ending]
    assert workspaces.leftovers() == []


def test_recent_leftover_is_not_offered(cli, interrupted, late):
    """What has changed in the last ten minutes may belong to another hdock, and is left alone.

    Case: `prune` deletes the zip that is being written in another terminal.
    Affects: core.workspaces.leftovers
    How: the engagement is as old as the lab, but its deletion has just begun: nine minutes ago.
    """
    left = interrupted("delete")
    for path in [*left.rglob("*"), left]:
        os.utime(path, (0, 0), follow_symlinks=False)
    late(minutes=9)
    assert workspaces.leftovers() == []
    assert "Leftovers" not in cli("prune", terminal=True).out


def test_only_what_hdock_left_is_a_leftover(cli, lab, late, isolated_home):
    """Links and other names are never taken for leftovers, and an old log is still read.

    Case: `prune` offers to delete a directory of the user's, or an old log breaks `ls`.
    Affects: core.workspaces.leftovers, core.journal.workspace_entries
    How: links and files with those names, a log with lines from before, damaged ones and ones
        that point to other files; and a real temporary directory of a creation.
    """
    outside = isolated_home / "outside"
    outside.mkdir()
    partial = isolated_home / ".a.zip.0123abcd.partial"
    partial.symlink_to(outside)
    (isolated_home / "mine.txt").touch()
    (lab.parent / ".delete-lab-0123abcd").symlink_to(outside)
    (lab.parent / ".delete-lab-0123abce").touch()
    (lab.parent / ".delete-mine").mkdir()
    (lab.parent / ".create-abcd_123").mkdir()
    lines = [
        '{"action":"delete","result":"ok","id":"old","detail":{}}',
        "{damaged",
        '{"action":"archive","result":"started","detail":[]}',
    ]
    for path in (partial, isolated_home / "mine.txt", isolated_home / ".gone.zip.01234567.partial"):
        detail = {"partial": str(path)}
        lines.append(json.dumps({"action": "archive", "result": "started", "detail": detail}))
    paths.workspaces_log().write_text("\n".join(lines), encoding="utf-8")
    late()
    found = [(left.path.name, left.origin) for left in workspaces.leftovers()]
    assert found == [(".create-abcd_123", "creation")]


def test_unrecorded_archive_does_not_happen(cli, interrupted, lab, isolated_home):
    """If its start cannot be logged, no zip is written.

    Case: an interrupted zip that nobody can find afterwards.
    Affects: core.workspaces.archive
    How: workspaces.log is a directory. `ls` still works.
    """
    paths.workspaces_log().mkdir()
    result = cli("archive", "lab-one")
    assert result.code == 1
    assert "Nothing was archived" in result.err
    assert list((isolated_home / "Downloads").iterdir()) == []
    assert cli("ls").code == 0
