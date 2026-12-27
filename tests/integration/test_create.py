import json
import shutil
import stat

import pytest

from hdock.core import paths
from hdock.core.process import Result


def test_created_engagement_is_private_and_usable(cli, podman, lab, journal_of):
    """After `create`, the engagement can be started and only its owner can see it.

    Case: engagement.yaml is written in a way hdock cannot read later, or the data is
        left visible to other users of the machine.
    Affects: core.engagements.create, core.engagements.start, cli.create
    How: create, start and ls in a row; permissions of every directory in the workspace.
    """
    assert cli("start", "lab-one").code == 0
    listing = cli("ls")
    assert "hdock:light-2026.12.22" in listing.out
    assert "running" in listing.out
    assert listing.err == ""
    directories = [lab, *(path for path in lab.rglob("*") if path.is_dir())]
    assert {stat.S_IMODE(path.stat().st_mode) for path in directories} == {0o700}
    assert (lab / "notes/findings/_template.md").is_file()
    assert [entry["action"] for entry in journal_of(lab)] == ["create", "scope", "start"]


def test_container_is_isolated(podman, image, lab, workspaces):
    """The container only has the expected options.

    Case: a permission, a port or a host directory slips in, or the shared directory
        is no longer read-only.
    Affects: core.engagements.create, core.podman.create_container
    How: every option Podman receives is compared with those in fase-1.md, section 8.
    """
    container = podman.container("lab-one")
    options = [option for option in container["Options"] if option[0] != "--cidfile"]
    shared = workspaces.parent / "shared"
    marker = json.loads((lab / ".hdock").read_text(encoding="utf-8"))
    assert container["Image"] == image
    assert sorted(options, key=str) == sorted(
        [
            ("--name", "hdock-lab-one"),
            ("--hostname", "lab-one"),
            ("--pull", "never"),
            ("--network", "pasta"),
            ("--init", None),
            ("--tz", "local"),
            ("--http-proxy", "false"),
            ("--mount", "type=bind,source={},target=/workspace".format(lab)),
            (
                "--mount",
                "type=bind,source={}/.hdock,target=/workspace/.hdock,readonly".format(lab),
            ),
            ("--mount", "type=bind,source={},target=/shared,readonly".format(shared)),
            ("--env", "HDOCK_ENGAGEMENT=lab-one"),
            ("--label", "io.hdock.managed=true"),
            ("--label", "io.hdock.engagement=lab-one"),
            ("--label", "io.hdock.workspace-uuid=" + marker["uuid"]),
        ],
        key=str,
    )


@pytest.mark.parametrize("left", ["both", "workspace", "container"])
def test_existing_engagement_is_never_overwritten(cli, podman, lab, workspaces, snapshot, left):
    """`create` with an id already in use changes nothing (R15).

    Case: an id is repeated and the data of the earlier engagement is lost.
    Affects: core.engagements.create
    How: the workspace, the container or both remain from an earlier engagement.
    """
    if left == "workspace":
        podman.containers.clear()
    if left == "container":
        shutil.rmtree(lab)
    files = snapshot(workspaces)
    containers = list(podman.containers)
    result = cli("create", "lab-one", "--modes", "light")
    assert result.code == 1
    assert "already exists" in result.err
    # The workspace can still be used, and without --data the name would not be free.
    assert ("start lab-one" in result.err) == (left != "container")
    assert ("rm lab-one --data" in result.err) == (left != "container")
    assert snapshot(workspaces) == files
    assert podman.containers == containers


def test_failed_creation_leaves_nothing(cli, podman, image, workspaces, isolated_home):
    """If Podman does not create the container, no workspace is left and the reason is shown (R14).

    Case: the id is taken by a half-made engagement that cannot be used.
    Affects: core.engagements.create
    How: the fake Podman fails on create; leftovers are looked for, hidden ones included.
    """
    podman.failures["create"] = Result(125, "", "Error: reason from Podman")
    result = cli("create", "lab-one", "--modes", "light")
    assert result.code == 1
    assert "reason from Podman" in result.err
    assert list(workspaces.iterdir()) == []
    assert list((isolated_home / "tmp").iterdir()) == []


def test_interrupted_creation_removes_only_its_own(cli, podman, lab, workspaces):
    """Ctrl+C deletes what was just created and keeps the other engagements.

    Case: a container without a workspace is left, or another engagement's is deleted.
    Affects: core.engagements.create, core.podman.create_container
    How: Ctrl+C right after Podman creates the second container.
    """
    podman.interrupted.add("create")
    assert cli("create", "lab-two", "--modes", "light").code == 130
    assert [item.name for item in workspaces.iterdir()] == ["lab-one"]
    assert podman.container("lab-two") is None
    assert podman.container("lab-one") is not None


def test_unrecorded_creation_is_kept_and_reported(cli, podman, image, workspaces):
    """If only the log fails, the engagement is kept and the user is told.

    Case: the action is not logged and the user never knows, or what was created is deleted.
    Affects: core.engagements.create, core.journal.record
    How: while Podman creates the container, management.log becomes a directory.
    """
    log = workspaces / "lab-one/logs/management.log"

    def break_log():
        log.unlink()
        log.mkdir()

    podman.before["create"] = break_log
    result = cli("create", "lab-one", "--modes", "light")
    assert result.code == 1
    assert "it was not logged" in result.err
    assert log.parent.is_dir()
    assert podman.container("lab-one") is not None


def test_workspace_path_is_mounted_as_is(cli, podman, image, isolated_home):
    """A path with a colon is mounted correctly, and one with a comma is rejected.

    Case: Podman reads part of the path as options and mounts another directory.
    Affects: core.engagements.create, core.podman.create_container
    How: config.toml with each path; with the comma, nothing must be created.
    """
    config = paths.config_file()
    config.parent.mkdir(parents=True)
    config.write_text('workspaces_dir = "~/with:colon"\n', encoding="utf-8")
    assert cli("create", "lab-one", "--modes", "light").code == 0
    expected = str(isolated_home / "with:colon/lab-one")
    assert podman.container("lab-one")["Mounts"][0]["Source"] == expected

    config.write_text('workspaces_dir = "~/with,comma"\n', encoding="utf-8")
    result = cli("create", "lab-two", "--modes", "light")
    assert result.code == 1
    assert "with,comma" in result.err
    assert not (isolated_home / "with,comma").exists()
    assert podman.container("lab-two") is None


@pytest.mark.parametrize(
    ("args", "code", "mentioned"),
    [([], 2, "Specify"), (["--modes", "light"], 1, "hdock build light")],
)
def test_creation_without_image_says_what_to_do(cli, podman, workspaces, args, code, mentioned):
    """Without an image to use, the error says what the next step is.

    Case: an engagement without an image is left, or the user does not know to build first.
    Affects: core.images.select, cli.create
    How: create without options, and with modes that have no image.
    """
    result = cli("create", "lab-one", *args)
    assert result.code == code
    assert mentioned in result.err
    assert not workspaces.exists()


@pytest.mark.parametrize(("days", "warned"), [(6, False), (8, True)])
def test_old_image_is_warned_about(cli, clock, image, days, warned):
    """With an image more than a week old, the user is warned but it goes on.

    Case: an engagement is started with outdated tools without knowing it.
    Affects: core.images.is_outdated, cli.create
    How: the clock is moved forward 6 and 8 days.
    """
    clock.advance(days=days)
    result = cli("create", "lab-one", "--modes", "light")
    assert result.code == 0
    assert ("Warning" in result.err) == warned


@pytest.mark.parametrize("command", ["create", "start", "stop", "rm"])
def test_invalid_id_does_not_reach_podman(cli, podman, isolated_home, command):
    """No command accepts an id that leads outside the workspaces directory (R16).

    Case: a new or changed command builds the path without validating the id.
    Affects: core.engagements, cli.main
    How: `../x` in each command.
    """
    result = cli(command, "../x")
    assert result.code == 2
    assert "../x" in result.err
    assert podman.calls == []
    assert not (isolated_home / ".local").exists()
