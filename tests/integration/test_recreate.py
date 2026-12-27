"""Starting an engagement whose container was deleted."""

import pytest
import yaml

from hdock.core.process import Result

NEW = "there is a new one with the same image"


@pytest.fixture
def orphan(cli, podman, lab):
    """`lab-one`, already started once and without a container. Returns its workspace."""
    assert cli("start", "lab-one").code == 0
    podman.containers.clear()
    podman.calls.clear()
    return lab


@pytest.fixture
def actions(lab, journal_of):
    return lambda: [entry["action"] for entry in journal_of(lab)]


def change_engagement(workspace, **image):
    file = workspace / "engagement.yaml"
    content = yaml.safe_load(file.read_text(encoding="utf-8"))
    content["image"].update(image)
    file.write_text(yaml.safe_dump(content), encoding="utf-8")


@pytest.mark.parametrize("command", ["start", "shell"])
@pytest.mark.parametrize("deleted_with", ["hdock", "podman"])
def test_new_container_is_like_the_first_one(
    cli, podman, monkeypatch, lab, image, snapshot, journal_of, command, deleted_with
):
    """`start` and `shell` create the container again, just like the first one, and say so.

    Case: the new container has another image, or loses an option that isolates it.
    Affects: core.engagements.start, core.engagements.open_shell, cli.start, cli.shell
    How: the container deleted with each program; the arguments Podman gets are compared with
        those of `create`, and the files of the workspace with the previous ones.
    """
    monkeypatch.setattr("sys.stdout.isatty", lambda: True, raising=False)
    first = podman.container("lab-one")
    if deleted_with == "hdock":
        result = cli("rm", "lab-one", "--yes")
        assert "hdock start lab-one" in result.out
    else:
        podman.containers.clear()
    before = snapshot(lab)
    result = cli(command, "lab-one", terminal=True)
    assert result.code == 0
    assert result.err.count(NEW) == 1
    second = podman.container("lab-one")
    assert (second["State"], second["Image"]) == ("running", image)
    for container in (first, second):
        container["Options"] = [item for item in container["Options"] if item[0] != "--cidfile"]
    assert second["Options"] == first["Options"]
    after = snapshot(lab)
    before.pop("logs/management.log")
    after.pop("logs/management.log")
    assert after == before
    entries = [entry for entry in journal_of(lab) if entry["action"] in ("recreate", "start")]
    assert [entry["action"] for entry in entries] == ["recreate", "start"]
    assert entries[0]["detail"] == {"image": "hdock:light-2026.12.22", "image_id": image}


@pytest.mark.parametrize("problem", ["missing", "same tag", "foreign"])
@pytest.mark.parametrize("command", ["start", "shell"])
def test_only_the_original_image_will_do(
    cli, podman, monkeypatch, orphan, snapshot, command, problem
):
    """Without the exact image, nothing is created and the user is told what is left.

    Case: the work goes on with other versions of the tools without anyone noticing, or the
        container makes hdock use an image that is not its own.
    Affects: core.images.is_available, core.engagements.start
    How: the image deleted, its tag on another one, and the ID of a foreign one in the file.
    """
    monkeypatch.setattr("sys.stdout.isatty", lambda: True, raising=False)
    if problem == "foreign":
        change_engagement(orphan, id=podman.add_image(["other:latest"], labels={}))
    else:
        podman.images.clear()
    if problem == "same tag":
        podman.add_image(["hdock:light-2026.12.22"])
    before = snapshot(orphan)
    result = cli(command, "lab-one", terminal=True)
    assert result.code == 1
    assert "hdock:light-2026.12.22" in result.err
    assert "hdock archive lab-one" in result.err
    assert podman.containers == []
    assert "create" not in podman.commands()
    assert snapshot(orphan) == before


def test_image_without_its_tag_is_still_the_same(cli, podman, orphan):
    """The image is recognized by its ID, even if its tag was removed.

    Case: `podman untag` leaves the engagement useless with its image still there.
    Affects: core.images.is_available
    How: the image without names, as Podman lists it.
    """
    podman.images[0].pop("Names")
    assert cli("start", "lab-one").code == 0


@pytest.mark.parametrize("problem", ["engagement", "scope", "unrecorded"])
def test_nothing_is_created_if_it_cannot_start(cli, podman, orphan, problem):
    """What prevents starting also prevents creating the container.

    Case: a container is left behind for an engagement whose scope nobody has explained.
    Affects: core.engagements.start
    How: each file broken, and a change of the scope by hand without a terminal.
    """
    if problem == "engagement":
        (orphan / "engagement.yaml").write_text("id: [", encoding="utf-8")
    elif problem == "scope":
        (orphan / "scope.yaml").write_text("exluded: []", encoding="utf-8")
    else:
        with (orphan / "scope.yaml").open("a", encoding="utf-8") as file:
            file.write("# More\n")
    assert cli("start", "lab-one").code == 1
    assert podman.containers == []


def test_failed_creation_is_recorded(cli, podman, orphan, actions, journal_of):
    """If Podman cannot create it, the reason is shown and logged, and the data stays.

    Case: the workspace is deleted, as when `create` fails.
    Affects: core.engagements.start
    How: the fake Podman fails on create.
    """
    podman.failures["create"] = Result(125, "", "Error: reason from Podman")
    result = cli("start", "lab-one")
    assert result.code == 1
    assert "reason from Podman" in result.err
    last = journal_of(orphan)[-1]
    assert (last["action"], last["result"]) == ("recreate", "error")
    assert (orphan / "engagement.yaml").is_file()


def test_interrupted_creation_leaves_no_container(cli, podman, orphan, isolated_home):
    """Ctrl+C deletes the new container and keeps the data.

    Case: a container that was never logged is left behind.
    Affects: core.engagements.start
    How: Ctrl+C right after Podman creates it.
    """
    podman.interrupted.add("create")
    assert cli("start", "lab-one").code == 130
    assert podman.containers == []
    assert (orphan / "engagement.yaml").is_file()
    assert list((isolated_home / "tmp").iterdir()) == []


def test_container_that_did_not_start_is_used_later(cli, podman, orphan, actions):
    """If the new container does not start, it stays, and the next start uses it.

    Case: each attempt fails because the name is taken, or nobody knows there is a new container.
    Affects: core.engagements.start
    How: the fake Podman fails on start once.
    """
    podman.failures["start"] = Result(125, "", "Error: reason from Podman")
    result = cli("start", "lab-one")
    assert result.code == 1
    assert "reason from Podman" in result.err
    assert NEW in result.err
    assert len(podman.containers) == 1
    podman.failures.clear()
    result = cli("start", "lab-one")
    assert (result.code, result.err) == (0, "")
    assert podman.commands().count("create") == 1
    assert actions()[-3:] == ["recreate", "start", "start"]


def test_missing_logs_and_container_are_both_told(cli, podman, orphan, actions):
    """Without a container or logs, both are created again and both are told.

    Case: one warning hides the other, and the user does not know what was lost.
    Affects: core.engagements.start, core.journal.restore
    How: without logs/history/ and without a container.
    """
    (orphan / "logs/history").rmdir()
    result = cli("start", "lab-one")
    assert result.code == 0
    assert NEW in result.err
    assert "part of the logs was missing" in result.err
    assert actions()[-3:] == ["logs_restored", "recreate", "start"]


def test_stop_says_how_to_create_it_again(cli, orphan):
    """`stop` without a container is an error that says how to go on.

    Case: the message leads to deleting an engagement that can still be used.
    Affects: core.engagements.stop
    How: `stop` on an engagement without a container.
    """
    result = cli("stop", "lab-one")
    assert result.code == 1
    assert "hdock start lab-one" in result.err
