"""The list of the files of a workspace, where the container can write anything."""

import os
from datetime import timedelta
from pathlib import PurePath

import pytest

from hdock.core import clock, files, inventory
from hdock.core.errors import HdockError
from hdock.core.files import ROOT, Item, Kind


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    directory = tmp_path / "workspace"
    directory.mkdir()
    monkeypatch.setattr(inventory, "workspace_path", lambda engagement_id: directory)
    return directory


def names(folder):
    return [item.name for item in folder.items]


def test_small_workspace_is_read_whole(workspace):
    """Each folder has its items in alphabetical order, hidden ones and logs included.

    Case: `logs/` or `.zshrc` are missing, or the capitals go before everything else.
    Affects: core.files.read_tree
    How: two levels of folders, with a hidden file, a capital letter and an empty folder.
    """
    (workspace / "logs/scope").mkdir(parents=True)
    (workspace / "evidence").mkdir()
    for name in ("Notes.md", ".zshrc", "scope.yaml", "evidence/nmap.xml"):
        (workspace / name).touch()
    tree = files.read_tree("lab")
    assert {str(path): names(folder) for path, folder in tree.items()} == {
        ".": [".zshrc", "evidence", "logs", "Notes.md", "scope.yaml"],
        "evidence": ["nmap.xml"],
        "logs": ["scope"],
        "logs/scope": [],
    }


@pytest.mark.parametrize(("count", "folders"), [(199, [".", "evidence"]), (200, ["."])])
def test_large_workspace_gives_only_its_first_level(workspace, count, folders):
    """With more than 200 items, the folders are left to be read when they are unfolded.

    Case: a workspace with the output of a scanner takes a minute to be shown.
    Affects: core.files.read_tree
    How: one folder with 199 files, 200 items in total, and with one more.
    """
    (workspace / "evidence").mkdir()
    for number in range(count):
        (workspace / "evidence/{}".format(number)).touch()
    assert [str(path) for path in files.read_tree("lab")] == folders


def test_each_item_says_what_it_is(workspace):
    """Links, pipes and strange dates are described without opening anything.

    Case: listing a pipe blocks the TUI, or a date from the year 5138 breaks it.
    Affects: core.files.read
    How: one item of each kind; one file changed two hours ago and another in the future.
    """
    now = clock.now().timestamp()
    (workspace / "folder").mkdir()
    (workspace / "new").write_bytes(b"x" * 10)
    os.utime(workspace / "new", (0, 10**11))
    (workspace / "old").touch()
    os.utime(workspace / "old", (0, now - 7200))
    (workspace / "link").symlink_to("/etc")
    os.mkfifo(workspace / "pipe")
    folder = files.read("lab", [ROOT])[ROOT]
    found = {item.name: item for item in folder.items}
    assert {name: item.kind for name, item in found.items()} == {
        "folder": Kind.FOLDER,
        "link": Kind.LINK,
        "new": Kind.FILE,
        "old": Kind.FILE,
        "pipe": Kind.SPECIAL,
    }
    assert found["link"].target == "/etc"
    assert (found["new"].size, found["new"].idle) == (10, timedelta())
    assert timedelta(hours=2) <= found["old"].idle < timedelta(hours=2, minutes=1)


def test_folder_with_too_many_items_says_how_many_are_missing(workspace):
    """The first 1000 are given, and the rest are only counted.

    Case: a folder with 100,000 files freezes the TUI, or seems to have only 1000.
    Affects: core.files.read
    How: a folder with 1002 files.
    """
    for number in range(1002):
        (workspace / "{:04}".format(number)).touch()
    folder = files.read("lab", [ROOT])[ROOT]
    assert (len(folder.items), folder.items[-1].name, folder.left_out) == (1000, "0999", 2)


@pytest.mark.parametrize("folder", ["evidence", "evidence/shots"])
def test_links_are_never_followed(workspace, folder):
    """A folder changed for a link is not listed, and is not given to the file manager.

    Case: the container links `evidence` to the user's home, and hdock shows it or opens it.
    Affects: core.files.read, core.files.folder_path, core.confined
    How: the folder, or the one it is in, is changed for a link to another with the same folders.
    """
    outside = workspace.parent / "outside"
    (outside / "shots").mkdir(parents=True)
    (outside / "shots/private").touch()
    (workspace / "evidence").symlink_to(outside)
    path = PurePath(folder)
    found = files.read("lab", [path])[path]
    assert found.items == ()
    assert "evidence is a link" in found.problem
    with pytest.raises(HdockError, match="evidence is a link"):
        files.folder_path("lab", path)
    # Nor when everything is read.
    assert list(files.read_tree("lab")) == [ROOT]


def test_folder_to_open_has_to_exist(workspace):
    """The path of a folder is given if it is still there.

    Case: the file manager opens the user's home, because the folder has just been deleted.
    Affects: core.files.folder_path
    How: the workspace, a folder of it and one that does not exist.
    """
    (workspace / "evidence").mkdir()
    assert files.folder_path("lab", ROOT) == workspace
    assert files.folder_path("lab", PurePath("evidence")) == workspace / "evidence"
    with pytest.raises(HdockError, match="notes: No such file or directory"):
        files.folder_path("lab", PurePath("notes"))


def test_folder_without_permission_does_not_hide_the_rest(workspace):
    """What cannot be read says so, and everything else is listed.

    Case: a folder that a tool leaves without permissions makes the whole tree fail.
    Affects: core.files.read_tree
    How: a folder that cannot be listed, another whose files cannot be looked at, and a file.
    """
    for name, mode in (("closed", 0o000), ("names", 0o400)):
        (workspace / name).mkdir()
        (workspace / name / "file").touch()
        (workspace / name).chmod(mode)
    (workspace / "scope.yaml").touch()
    try:
        tree = files.read_tree("lab")
    finally:
        for name in ("closed", "names"):
            (workspace / name).chmod(0o700)
    assert names(tree[ROOT]) == ["closed", "names", "scope.yaml"]
    assert tree[PurePath("closed")].problem == "Permission denied"
    assert tree[PurePath("names")].items == (Item("file", Kind.UNREADABLE),)


def test_item_deleted_while_reading_is_left_out(workspace, monkeypatch):
    """What disappears between the list of names and its data is not shown.

    Case: a tool that deletes its temporary files makes the tree fail now and then.
    Affects: core.files.read
    How: a link that is gone when its target is read, next to a file.
    """

    def gone(*args, **options):
        raise FileNotFoundError(2, "No such file or directory")

    (workspace / "link").symlink_to("/etc")
    (workspace / "scope.yaml").touch()
    monkeypatch.setattr(files.os, "readlink", gone)
    assert names(files.read("lab", [ROOT])[ROOT]) == ["scope.yaml"]
