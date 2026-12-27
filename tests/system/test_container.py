import json
import os

import pytest
from real_podman import PREFIX, podman, read_actions

pytestmark = [pytest.mark.podman, pytest.mark.usefixtures("light_image")]


def test_engagements_only_reach_their_own_files(real):
    """Each engagement writes to its workspace, as the user, and nowhere else (R11-R13).

    Case: one client's data is visible from another's engagement, or belongs to an internal
        user and cannot be deleted.
    Affects: core.creation.create, core.podman.create_container
    How: two engagements; the first creates a file and the second searches its whole system.
    """
    workspace = real.create("lab-one")
    real.create("lab-two")
    for name in ("lab-one", "lab-two"):
        assert real.run("start", name).returncode == 0

    created = real.inside("lab-one", "touch", "/workspace/evidence/capture-lab-one")
    assert created.returncode == 0
    assert (workspace / "evidence/capture-lab-one").stat().st_uid == os.getuid()

    search = "find / -path /proc -prune -o -name capture-lab-one -print 2>/dev/null"
    assert real.inside("lab-one", "sh", "-c", search).stdout != ""
    assert real.inside("lab-two", "sh", "-c", search).stdout == ""

    assert real.inside("lab-one", "touch", "/shared/x").returncode != 0
    assert list(real.shared.iterdir()) == []


def test_real_states_are_understood(real):
    """`start`, `stop` and `ls` get the real states right, even if Podman is used (R17, R19).

    Case: Podman gives a state another name and hdock thinks the engagement is still running.
    Affects: core.containers.Container, core.engagements
    How: each command is repeated and the container is stopped with `podman stop`.
    """
    real.create("lab-one")
    assert "stopped" in real.run("ls").stdout
    assert [real.run("start", "lab-one").returncode for _ in range(2)] == [0, 0]
    assert "running" in real.run("ls").stdout
    podman("stop", PREFIX + "lab-one")
    assert "stopped" in real.run("ls").stdout
    assert real.run("start", "lab-one").returncode == 0
    assert [real.run("stop", "lab-one").returncode for _ in range(2)] == [0, 0]
    assert real.container("lab-one")["State"]["Running"] is False


def test_removal_keeps_the_workspace(real):
    """`rm` deletes the running container and does not touch the data (R18).

    Case: when deleting the container, Podman also takes what is mounted in it.
    Affects: core.engagements.remove_container
    How: file created from inside and `rm --yes` with the container running.
    """
    workspace = real.create("lab-one")
    real.run("start", "lab-one")
    real.inside("lab-one", "sh", "-c", "echo data > /workspace/evidence/test.txt")
    before = {path for path in workspace.rglob("*")}
    assert real.run("rm", "lab-one", "--yes").returncode == 0
    assert real.container("lab-one") is None
    assert {path for path in workspace.rglob("*")} == before
    assert (workspace / "evidence/test.txt").read_text(encoding="utf-8") == "data\n"


def test_engagement_goes_on_without_its_container(real):
    """After deleting the container with Podman, `shell` goes on with the same data.

    Case: `podman container prune` leaves every stopped engagement useless.
    Affects: core.engagements.open_shell, core.engagements.start, core.podman.create_container
    How: a file and a command in a first shell, `podman rm` and another shell.
    """
    workspace = real.create("lab-one")
    first = real.container("lab-one")
    shell = real.shell("lab-one")
    assert shell.run("echo data > /workspace/evidence/test.txt") == 0
    shell.send("exit\r")
    assert shell.wait() == 0
    podman("rm", "--force", "--time", "1", PREFIX + "lab-one")
    shell = real.shell("lab-one")
    shell.expect("there is a new one with the same image")
    assert shell.run("grep data /workspace/evidence/test.txt") == 0
    second = real.container("lab-one")
    assert second["Id"] != first["Id"]
    assert second["Image"] == first["Image"]
    assert second["Config"]["Labels"] == first["Config"]["Labels"]
    assert read_actions(workspace)[-3:] == ["recreate", "start", "shell_open"]


def test_marker_is_protected_inside_the_container(real):
    """The workspace's identity cannot be removed or changed from the container.

    Case: a tool that cleans /workspace leaves the engagement unrecognizable.
    Affects: core.creation.create
    How: as root, deleting, moving, overwriting, changing permissions and unmounting are tried.
    """
    marker = real.create("lab-one") / ".hdock"
    before = marker.read_bytes()
    content = json.loads(before)
    assert marker.stat().st_mode & 0o777 == 0o400
    labels = real.container("lab-one")["Config"]["Labels"]
    assert content["id"] == labels["io.hdock-test.engagement"] == "lab-one"
    assert content["uuid"] == labels["io.hdock-test.workspace-uuid"]
    assert real.run("start", "lab-one").returncode == 0
    for attempt in ("rm -f {0}", "mv {0} {0}x", "echo x > {0}", "chmod 600 {0}", "umount {0}"):
        script = attempt.format("/workspace/.hdock")
        assert real.inside("lab-one", "sh", "-c", script).returncode != 0, script
    assert real.inside("lab-one", "cat", "/workspace/.hdock").stdout.encode() == before
    assert marker.read_bytes() == before
