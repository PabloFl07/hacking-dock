import hashlib
import json
import os
import shutil
import socket
import stat
import subprocess

import pytest

from hdock.core import paths, zips


@pytest.fixture
def finished(cli, podman, lab, clock):
    """Engagement `lab-one` without a container, with one piece of evidence, 40 days old."""
    (lab / "evidence/capture.txt").write_text("data\n", encoding="utf-8")
    podman.containers.clear()
    clock.advance(days=40)
    return lab


@pytest.fixture
def downloads(isolated_home):
    directory = isolated_home / "Downloads"
    directory.mkdir()
    config = isolated_home / ".config"
    config.mkdir()
    text = '# comment\nXDG_DOWNLOAD_DIR="$HOME/Downloads"\n'
    (config / "user-dirs.dirs").write_text(text, encoding="utf-8")
    return directory


def history():
    file = paths.workspaces_log()
    if not file.exists():
        return []
    return [json.loads(line) for line in file.read_text(encoding="utf-8").splitlines()]


def test_deletion_frees_the_name(cli, finished, workspaces):
    """After deleting a workspace, its name can be used again and there is a record of it.

    Case: leftovers remain and `create` keeps saying the name is taken.
    Affects: core.workspaces.delete, core.creation.create
    How: confirmed deletion, general log and new engagement with the same id.
    """
    result = cli("rm", "lab-one", "--data", answers="lab-one\n", terminal=True)
    assert result.code == 0
    assert list(workspaces.iterdir()) == []
    assert [(entry["action"], entry["id"]) for entry in history()] == [("delete", "lab-one")] * 2
    assert [entry["result"] for entry in history()] == ["started", "ok"]
    assert stat.S_IMODE(paths.workspaces_log().stat().st_mode) == 0o600
    assert cli("create", "lab-one", "--modes", "light").code == 0


def test_links_are_never_followed(cli, finished, isolated_home, downloads):
    """Neither archiving nor deleting reach what is outside the workspace.

    Case: a link created inside the container causes a personal directory of the user to be
        copied or deleted.
    Affects: core.workspaces.archive, core.workspaces.delete
    How: links to a directory and a file outside; then, the workspace itself is one.
    """
    outside = isolated_home / "personal"
    outside.mkdir()
    (outside / "key.txt").write_text("private", encoding="utf-8")
    shutil.copy(finished / ".hdock", outside)
    (finished / "evidence/directory").symlink_to(outside)
    (finished / "evidence/file").symlink_to(outside / "key.txt")
    result = cli("archive", "lab-one", answers="lab-one\n", terminal=True)
    assert result.code == 0
    assert not finished.exists()
    assert (outside / "key.txt").read_text(encoding="utf-8") == "private"
    file = next(downloads.iterdir())
    listed = subprocess.run(["unzip", "-p", str(file)], capture_output=True, check=True)
    assert b"private" not in listed.stdout

    finished.symlink_to(outside)
    assert "lab-one" in cli("ls").out
    for args in (["rm", "lab-one", "--data"], ["archive", "lab-one"]):
        result = cli(*args, answers="lab-one\n", terminal=True)
        assert result.code == 1
        assert "is a link" in result.err
    assert (outside / "key.txt").exists()


@pytest.mark.parametrize("args", [["rm", "lab-one", "--data"], ["archive", "lab-one"]])
def test_unreadable_files_stop_everything(cli, finished, downloads, args):
    """If something cannot be read or deleted, nothing starts and the user is told how to fix it.

    Case: half the workspace is deleted, or the zip lacks a file and nobody notices.
    Affects: core.workspaces.check_deletable, core.workspaces.archive
    How: directory without write permission; after the suggested command, it works.
    """
    locked = finished / "evidence"
    locked.chmod(0o500)
    result = cli(*args, answers="lab-one\n", terminal=True)
    assert result.code == 1
    fix = "chmod -R u+rwX {}".format(finished)
    assert fix in result.err
    assert (locked / "capture.txt").exists()
    assert list(downloads.iterdir()) == []
    subprocess.run(fix.split(), check=True)
    assert cli(*args, answers="lab-one\n", terminal=True).code == 0
    assert not finished.exists()


def test_unrecorded_deletion_does_not_happen(cli, finished):
    """If there can be no record of it, nothing is deleted.

    Case: an engagement disappears and there is no way to know what happened to it.
    Affects: core.workspaces.delete
    How: workspaces.log is a directory.
    """
    paths.workspaces_log().mkdir()
    result = cli("rm", "lab-one", "--data", answers="lab-one\n", terminal=True)
    assert result.code == 1
    assert "no record of it" in result.err
    assert finished.is_dir()


def test_failed_deletion_says_what_is_left(cli, finished, workspaces, monkeypatch):
    """If deleting is cut short, the remaining directory is named and does not pass as a workspace.

    Case: an incomplete workspace is left that `ls` shows as if it were fine.
    Affects: core.workspaces.delete
    How: simulated shutil.rmtree that fails.
    """

    def fail(path):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(shutil, "rmtree", fail)
    result = cli("rm", "lab-one", "--data", answers="lab-one\n", terminal=True)
    left = next(workspaces.iterdir())
    assert result.code == 1
    assert str(left) in result.err
    assert "lab-one" not in cli("ls").out
    assert [entry["result"] for entry in history()] == ["started", "error"]


def test_prune_asks_for_each_one(cli, podman, finished, workspaces):
    """`prune` asks about each engagement without a container and respects each answer.

    Case: one confirmation counts for all, or a different one from the one shown is deleted.
    Affects: cli.prune
    How: four workspaces; the first is kept, deleting the second is attempted with the name
        of another, the third is deleted, and the fourth has a container.
    """
    for name in ("lab-beta", "lab-gamma"):
        cli("create", name, "--modes", "light")
    podman.containers.clear()
    cli("create", "lab-delta", "--modes", "light")
    result = cli("prune", answers="\nlab-one\nlab-gamma\n", terminal=True)
    assert result.code == 0
    assert "Deleted: 1. Kept: 2. With a container, not reviewed: 1." in result.out
    left = {item.name for item in workspaces.iterdir()}
    assert left == {"lab-one", "lab-beta", "lab-delta"}


def test_archive_can_be_restored(cli, finished, downloads, tmp_path, snapshot):
    """What is extracted from the zip is identical to the workspace.

    Case: when a piece of evidence is needed, it is missing, empty or has other contents.
    Affects: core.workspaces.archive
    How: non-ASCII names, binary file, empty directory, a date in 1970 and a link; it is
        extracted with the unzip program, not with Python.
    """
    (finished / "evidence/año nuevo.bin").write_bytes(bytes(range(256)) * 20_000)
    (finished / "evidence/empty").mkdir()
    (finished / "evidence/link").symlink_to("capture.txt")
    os.utime(finished / "evidence/capture.txt", (0, 0))
    before = snapshot(finished)
    result = cli("archive", "lab-one", answers="\n", terminal=True)
    file = next(downloads.iterdir())
    assert result.code == 0
    assert file.name.startswith("lab-one-20270131T")
    assert stat.S_IMODE(file.stat().st_mode) == 0o600
    subprocess.run(["unzip", "-q", str(file), "-d", str(tmp_path)], check=True)
    assert (tmp_path / "lab-one/evidence/link").readlink().name == "capture.txt"
    assert snapshot(tmp_path / "lab-one") == before == snapshot(finished)
    digest = hashlib.sha256(file.read_bytes()).hexdigest()
    assert history()[1]["detail"] == {"path": str(file), "sha256": digest}
    assert digest in result.out


@pytest.mark.parametrize("failure", ["write", "ctrl+c", "altered zip"])
def test_bad_archive_is_discarded(cli, finished, downloads, snapshot, monkeypatch, failure):
    """If the zip is not faithful, it is discarded and deleting the original is not offered.

    Case: the workspace is deleted trusting an incomplete zip.
    Affects: core.workspaces.archive
    How: disk full or Ctrl+C while saving a file, and other contents in the zip once written.
    """
    original = zips._add_file

    def add(target, path, name):
        if failure == "write":
            raise OSError(28, "No space left on device")
        if failure == "ctrl+c":
            raise KeyboardInterrupt
        return original(target, finished / "engagement.yaml", name)

    def add_wrong(target, path, name):
        add(target, path, name)
        return hashlib.sha256(path.read_bytes()).hexdigest()

    monkeypatch.setattr(zips, "_add_file", add_wrong)
    before = snapshot(finished)
    result = cli("archive", "lab-one", answers="lab-one\n", terminal=True)
    assert result.code != 0
    assert list(downloads.iterdir()) == []
    assert snapshot(finished) == before
    assert [entry["result"] for entry in history()] == ["started", "error"]


def test_unsupported_items_are_named_before_deleting(cli, finished, downloads, monkeypatch):
    """What does not fit in the zip is said before asking about deletion.

    Case: the original is deleted in the belief that the zip contains everything.
    Affects: core.workspaces.archive, cli.archive
    How: a socket inside the workspace.
    """
    with socket.socket(socket.AF_UNIX) as server:
        # The path of a socket cannot be longer than about 100 characters.
        with monkeypatch.context() as patch:
            patch.chdir(finished)
            server.bind("service.sock")
        result = cli("archive", "lab-one", answers="\n", terminal=True)
    assert result.code == 0
    assert result.err.index("service.sock") < result.err.index("type its name")


def test_names_that_do_not_fit_in_a_zip_are_rewritten(cli, finished, downloads, tmp_path):
    """Names that are not UTF-8 are written another way, without losing or mixing anything.

    Case: a file brought from Windows prevents archiving, or takes the place of another.
    Affects: core.workspaces.archive
    How: a file whose new name is taken by another, a directory with something inside and a
        link; it is extracted with the unzip program. The original does not change.
    """
    evidence = finished / "evidence"
    (evidence / "shot\udce9.png").write_bytes(b"strange")
    (evidence / r"shot\xe9.png").write_bytes(b"normal")
    (evidence / "dir\udcff").mkdir()
    (evidence / "dir\udcff/inside\udce9").write_bytes(b"inside")
    (evidence / "dir\udcff/plain").write_bytes(b"plain")
    (evidence / "link\udce9").symlink_to("capture.txt")
    result = cli("archive", "lab-one", answers="\n", terminal=True)
    assert result.code == 0
    file = next(downloads.iterdir())
    subprocess.run(["unzip", "-q", str(file), "-d", str(tmp_path)], check=True)
    extracted = tmp_path / "lab-one/evidence"
    assert (extracted / r"shot\xe9.png").read_bytes() == b"normal"
    assert (extracted / r"shot\xe9.2.png").read_bytes() == b"strange"
    assert (extracted / r"dir\xff/inside\xe9").read_bytes() == b"inside"
    assert (extracted / r"dir\xff/plain").read_bytes() == b"plain"
    assert (extracted / r"link\xe9").readlink().name == "capture.txt"
    for name in (r"shot\xe9.2.png", r"dir\xff", r"dir\xff/inside\xe9", r"link\xe9"):
        assert "lab-one/evidence/" + name in result.err
    assert "plain" not in result.err
    assert (evidence / "shot\udce9.png").read_bytes() == b"strange"


def test_names_cannot_send_codes_to_the_terminal(cli, finished, downloads, monkeypatch):
    """The names that `archive` lists are shown without control characters.

    Case: a file created in the container hides that it is not in the zip.
    Affects: core.workspaces.archive, cli.archive
    How: a socket and a name that is not UTF-8, both with an escape.
    """
    (finished / "x\x1b[2J\udce9").touch()
    with socket.socket(socket.AF_UNIX) as server:
        with monkeypatch.context() as patch:
            patch.chdir(finished)
            server.bind("y\x1b[2J\udce9")
        result = cli("archive", "lab-one")
    assert result.code == 0
    assert "\x1b" not in result.err
    assert r"lab-one/x\x1b[2J\xe9" in result.err
    # Not among the renamed ones: it is not in the zip at all.
    assert result.err.count(r"lab-one/y\x1b[2J\xe9") == 1


def test_archive_goes_to_the_chosen_folder(cli, finished, downloads, isolated_home):
    """--dest rules, then config.toml and, if there is nothing, Downloads.

    Case: the zip of an engagement ends up in a synced directory nobody chose.
    Affects: core.paths.archive_dir, core.workspaces.archive
    How: the three ways, a directory that does not exist and the workspace itself.
    """
    fixed = isolated_home / "archive"
    once = isolated_home / "usb"
    fixed.mkdir()
    once.mkdir()
    assert cli("archive", "lab-one").code == 0
    config = paths.config_file()
    config.parent.mkdir(parents=True)
    config.write_text('archive_dir = "~/archive"\n', encoding="utf-8")
    assert cli("archive", "lab-one").code == 0
    assert cli("archive", "lab-one", "--dest", str(once)).code == 0
    assert [len(list(folder.iterdir())) for folder in (downloads, fixed, once)] == [1, 1, 1]

    for wrong in (isolated_home / "missing", finished / "notes"):
        assert cli("archive", "lab-one", "--dest", str(wrong)).code == 1
    assert not (isolated_home / "missing").exists()


@pytest.mark.parametrize("content", [None, 'XDG_DOWNLOAD_DIR="$HOME/"\n'])
def test_unknown_downloads_folder_is_asked_for(cli, finished, isolated_home, content):
    """If there is no Downloads directory, one is asked for instead of guessing.

    Case: the zip turns up loose in the home directory or in a made-up one.
    Affects: core.paths.archive_dir
    How: without user-dirs.dirs, and with Downloads disabled.
    """
    if content is not None:
        (isolated_home / ".config").mkdir()
        (isolated_home / ".config/user-dirs.dirs").write_text(content, encoding="utf-8")
    result = cli("archive", "lab-one")
    assert result.code == 1
    assert "--dest" in result.err
