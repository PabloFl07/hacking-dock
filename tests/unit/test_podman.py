import pytest

from hdock.core import podman
from hdock.core.errors import PodmanError
from hdock.core.process import Result


@pytest.fixture
def fake_process(monkeypatch):
    """Replaces process.run: stores the commands and answers what it is told to."""

    class FakeProcess:
        result = Result(0, "", "")
        calls = []

        def run(self, args):
            self.calls.append(args)
            return self.result

    fake = FakeProcess()
    fake.calls = []
    monkeypatch.setattr(podman.process, "run", fake.run)
    return fake


def test_podman_failure_keeps_original_message(fake_process):
    """If Podman fails, the user sees Podman's message.

    Case: the error only says that it failed and there is no way to know why.
    Affects: core.podman.run
    How: simulated process that exits with 125 and a message on stderr.
    """
    fake_process.result = Result(125, "", "Error: no such image\n")
    with pytest.raises(PodmanError, match="Error: no such image"):
        podman.run(["start", "x"])
    assert fake_process.calls == [["podman", "start", "x"]]


def test_run_json_returns_parsed_answer(fake_process):
    """An answer in JSON is returned as data.

    Case: the answer arrives as text and the other modules have to interpret it.
    Affects: core.podman.run_json
    How: simulated process that answers a list with one object.
    """
    fake_process.result = Result(0, '[{"Id": "abc"}]\n', "")
    assert podman.run_json(["ps", "--format", "json"]) == [{"Id": "abc"}]


@pytest.mark.parametrize(
    "call", [lambda: podman.run_json(["ps", "--format", "json"]), podman.version]
)
def test_unexpected_answer_is_a_podman_error(fake_process, call):
    """An answer that cannot be understood gives a clear error.

    Case: Podman changes its format and the user sees a Python traceback.
    Affects: core.podman.run_json, core.podman.version
    How: simulated process that exits with 0 and answers unformatted text.
    """
    fake_process.result = Result(0, "this is not what was expected", "")
    with pytest.raises(PodmanError, match="this is not what was expected"):
        call()


@pytest.mark.parametrize(
    ("output", "expected"), [("6.2.1\n", (6, 2, 1)), ("5.0.0-rc1\n", (5, 0, 0))]
)
def test_version_is_read_as_numbers(fake_process, output, expected):
    """The version can be compared, even if it is a release candidate.

    Case: compared as text, version 10 seems earlier than 5.
    Affects: core.podman.version
    How: simulated process that answers a normal version and one with a suffix.
    """
    fake_process.result = Result(0, output, "")
    assert podman.version() == expected
