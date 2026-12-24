import shlex
import subprocess
import zipfile

import pytest

pytestmark = [pytest.mark.podman, pytest.mark.usefixtures("light_image")]


def test_files_of_other_container_users_can_be_archived(real, tmp_path):
    """Files of another user of the container do not block the workspace (R37).

    Case: a database leaves files the user can neither read nor delete, and the workspace
        stays forever.
    Affects: core.workspaces
    How: private file of another uid; the commands the error suggests are run and the cycle
        is completed: archive, delete and create again.
    """
    workspace = real.create("lab-one")
    real.run("start", "lab-one")
    script = "mkdir -m 700 /workspace/db && echo data > /workspace/db/f && chown -R 999:999 {}"
    assert real.inside("lab-one", "sh", "-c", script.format("/workspace/db")).returncode == 0
    assert real.run("rm", "lab-one", "--yes").returncode == 0
    archives = tmp_path / "archives"
    archives.mkdir()
    archive = ["archive", "lab-one", "--dest", str(archives)]

    refused = real.run(*archive)
    assert refused.returncode == 1
    assert list(archives.iterdir()) == []
    commands = [line for line in refused.stderr.splitlines() if line.startswith("  ")]
    assert "podman unshare" in commands[0]
    for command in commands:
        subprocess.run(shlex.split(command), check=True)

    terminal = real.terminal(*archive)
    terminal.expect("type its name")
    terminal.send("lab-one\r")
    assert terminal.wait() == 0
    with zipfile.ZipFile(next(archives.iterdir())) as file:
        assert file.read("lab-one/db/f") == b"data\n"
    assert not workspace.exists()
    real.create("lab-one")


@pytest.mark.parametrize("running", [False, True])
def test_whole_engagement_can_be_deleted(real, running):
    """`rm --data` deletes the container and the directory, and the name is free again.

    Case: the marker's mount prevents deleting the directory, or the container is left.
    Affects: core.workspaces.delete
    How: container stopped and running; then another is created with the same name.
    """
    workspace = real.create("lab-one")
    if running:
        assert real.run("start", "lab-one").returncode == 0
    terminal = real.terminal("rm", "lab-one", "--data")
    terminal.expect("type its name")
    terminal.send("lab-one\r")
    assert terminal.wait() == 0
    assert real.container("lab-one") is None
    assert not workspace.exists()
    real.create("lab-one")
