import pytest
from real_podman import read_commands

pytestmark = pytest.mark.podman


def test_full_walkthrough(real, request):
    """The phase 1 walkthrough works from start to finish, from `setup` to `rm`.

    Case: each command works on its own, but not one after another from scratch.
    Affects: hdock
    How: the commands in fase-1.md, section 1, typed in a simulated terminal. From
        `setup`, only creating the temporary directories is accepted.
    """
    setup = real.terminal("setup")
    setup.expect("[y/N]")
    assert setup.text.count("Fix for") == 1
    assert 'Fix for "Directories"' in setup.text
    setup.send("y\r")
    assert setup.wait() == 0
    assert real.workspaces.is_dir()

    # `hdock build light`: the image that the other tests share afterwards.
    image = request.getfixturevalue("image")

    workspace = real.create("lab-demo")
    shell = real.shell("lab-demo")
    assert shell.run("nmap --version") == 0
    assert shell.run("echo hello > /workspace/notes/test.txt") == 0
    shell.send("exit\r")
    assert shell.wait() == 0

    listed = real.run("ls").stdout.splitlines()[1]
    for expected in ("lab-demo", "running", "light"):
        assert expected in listed
    assert image["RepoTags"][0].removeprefix("localhost/") in listed

    assert real.run("stop", "lab-demo").returncode == 0
    removal = real.terminal("rm", "lab-demo")
    removal.expect("[y/N]")
    removal.send("y\r")
    assert removal.wait() == 0
    assert real.container("lab-demo") is None

    assert (workspace / "notes/test.txt").read_text(encoding="utf-8") == "hello\n"
    commands = [entry["cmd"] for entry in read_commands(workspace) if "cmd" in entry]
    assert commands == ["nmap --version", "echo hello > /workspace/notes/test.txt", "exit"]
