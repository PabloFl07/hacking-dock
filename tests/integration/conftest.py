import json

import pytest

TAG = "hdock:light-2026.12.22"


@pytest.fixture
def image(podman, clock):
    """Freshly built `light` image. Returns its ID."""
    return podman.add_image([TAG])


@pytest.fixture
def lab(cli, image, workspaces):
    """Freshly created engagement `lab-one`. Returns its workspace."""
    assert cli("create", "lab-one", "--modes", "light").code == 0
    return workspaces / "lab-one"


@pytest.fixture
def journal_of():
    """Reads the `management.log` of a workspace."""

    def read(workspace):
        lines = (workspace / "logs/management.log").read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines]

    return read


@pytest.fixture
def snapshot():
    """Permissions and contents of everything in a directory, hidden items included."""

    def take(directory):
        found = {}
        for path in directory.rglob("*"):
            content = None
            if path.is_file():
                content = path.read_bytes()
            found[str(path.relative_to(directory))] = (path.stat().st_mode, content)
        return found

    return take
