import json

import pytest

from hdock.core import paths
from hdock.core.process import Result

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
def document(isolated_home):
    file = isolated_home / "signed papers.pdf"
    file.write_bytes(b"Signed")
    return file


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


@pytest.fixture
def editor(podman, monkeypatch, isolated_home):
    """An editor that writes each of `texts` in turn. `seen` is what it found on opening."""

    class Editor:
        def __init__(self):
            self.texts = []
            self.seen = []
            self.exit_code = 0
            self.meanwhile = None
            self.runtime = isolated_home / "runtime"

        def __call__(self, args):
            file = paths.Path(args[-1])
            assert file.is_relative_to(self.runtime)
            assert file.parent.stat().st_mode & 0o077 == 0
            self.seen.append(file.read_text(encoding="utf-8"))
            text = self.texts.pop(0)
            if text is not None:
                file.write_text(text, encoding="utf-8")
            if self.meanwhile is not None:
                self.meanwhile()
            return Result(self.exit_code, "", "")

    found = Editor()
    found.runtime.mkdir()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(found.runtime))
    monkeypatch.setenv("EDITOR", "ed --wait")
    podman.programs["ed"] = found
    yield found
    # Nothing of the client is left there, however it ended.
    assert list(found.runtime.iterdir()) == []
