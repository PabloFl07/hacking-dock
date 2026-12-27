import json
import os

import pytest

from hdock.core import inventory

VALID = {
    "schema_version": 1,
    "uuid": "3f2b8c1e-0000-4000-8000-000000000001",
    "id": "lab-one",
    "created_at": "2026-12-22T13:40:00+01:00",
}


def changed(**changes):
    return json.dumps(dict(VALID, **changes))


def without(key):
    return json.dumps({name: value for name, value in VALID.items() if name != key})


@pytest.fixture
def directory(workspaces):
    """Empty `lab-one` directory among the workspaces."""
    path = workspaces / "lab-one"
    path.mkdir(parents=True)
    return path


def reasons():
    return [(foreign.path.name, foreign.reason) for foreign in inventory.foreign_dirs()]


@pytest.mark.parametrize("mode", [0o400, 0o600])
def test_valid_marker_identifies_the_workspace(directory, mode):
    """A directory with its marker is hdock's, even if the permissions have changed.

    Case: the `chmod -R u+rwX` that hdock itself suggests leaves the workspace unusable.
    Affects: core.markers.read, core.inventory.foreign_dirs
    How: marker with an extra key, in 0400 and in 0600.
    """
    file = directory / ".hdock"
    file.write_text(changed(extra="x"), encoding="utf-8")
    file.chmod(mode)
    assert reasons() == []


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (None, "it has no marker"),
        ("id: [", "damaged"),
        ("", "damaged"),
        ("[]", "schema_version is missing"),
        (b"\xff\xfe", "damaged"),
        (without("schema_version"), "schema_version is missing"),
        (without("uuid"), "uuid is missing"),
        (without("id"), "id is missing"),
        (without("created_at"), "created_at is missing"),
        (changed(schema_version=2), "schema_version 2"),
        (changed(schema_version=True), "schema_version is not of the expected type"),
        (changed(uuid="lab"), "damaged"),
        (changed(id="../x"), "invalid id"),
        (changed(id=7), "id is not of the expected type"),
        (changed(id="lab-two"), "belongs to lab-two"),
        (changed(created_at="2026-12-22T13:40:00"), "time zone"),
    ],
)
def test_wrong_marker_makes_the_folder_foreign(directory, content, reason):
    """Without a valid marker the directory is foreign, and the reason is given.

    Case: hdock takes a user's directory or a renamed copy as its own, and offers to delete it.
    Affects: core.markers.read, core.inventory.foreign_dirs
    How: no marker, unreadable contents, missing or invalid fields and another directory's id.
    """
    if isinstance(content, str):
        content = content.encode()
    if content is not None:
        (directory / ".hdock").write_bytes(content)
    found = reasons()
    assert [name for name, _ in found] == ["lab-one"]
    assert reason in found[0][1]


@pytest.mark.parametrize("kind", ["link", "directory", "pipe"])
def test_marker_must_be_a_regular_file(directory, tmp_path, kind):
    """The marker only counts if it is a regular file.

    Case: a link to another directory's marker makes it pass as a workspace, or a pipe
        leaves `hdock ls` hanging.
    Affects: core.markers.read, core.inventory.foreign_dirs
    How: link to a correct marker, directory and named pipe.
    """
    marker = directory / ".hdock"
    if kind == "link":
        (tmp_path / "original").write_text(changed(), encoding="utf-8")
        marker.symlink_to(tmp_path / "original")
    elif kind == "directory":
        marker.mkdir()
    else:
        os.mkfifo(marker)
    assert reasons() == [("lab-one", "its marker is not a regular file")]


def test_unreadable_marker_is_explained(directory):
    """If there is no permission to read the marker, the reason says so.

    Case: `ls` fails completely, or the user thinks the marker has been lost.
    Affects: core.markers.read, core.inventory.foreign_dirs
    How: correct marker with permissions 000.
    """
    marker = directory / ".hdock"
    marker.write_text(changed(), encoding="utf-8")
    marker.chmod(0)
    assert "cannot be read" in reasons()[0][1]
