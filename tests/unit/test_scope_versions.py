"""Which version of the scope is recorded, whatever the log says."""

import hashlib
import json

import pytest

from hdock.core import scope_versions

OLD = b"targets: [a]\nwindow: x\n"
NEW = b"targets: [b]\nwindow: x\n"


@pytest.fixture
def workspace(tmp_path):
    (tmp_path / "logs").mkdir()
    return tmp_path


def recorded(workspace, content):
    scope_versions.record(workspace, None, scope_versions.keep(workspace, content), None)


def restored(*missing):
    return {"action": "logs_restored", "result": "ok", "detail": {"missing": list(missing)}}


def write_log(workspace, *entries):
    """Adds lines as the container could: anything."""
    with (workspace / "logs/management.log").open("a", encoding="utf-8") as log:
        for entry in entries:
            if not isinstance(entry, str):
                entry = json.dumps(entry)
            log.write(entry + "\n")


def test_change_says_what_was_there_before(workspace):
    """A change is compared with the last version, not with the first.

    Case: the user is shown differences that were already explained.
    Affects: core.scope_versions.find_change, core.scope_versions.Change
    How: two versions recorded, and the first one again.
    """
    recorded(workspace, OLD)
    recorded(workspace, NEW)
    assert scope_versions.find_change(workspace, NEW) is None
    change = scope_versions.find_change(workspace, OLD)
    assert change.previous == hashlib.sha256(NEW).hexdigest()
    assert change.lines[-3:] == ("-targets: [b]", "+targets: [a]", " window: x")


@pytest.mark.parametrize(
    ("entries", "needed"),
    [
        ([], False),
        ([{"action": "stop", "result": "ok"}], False),
        ([{"action": "start", "result": "error"}], False),
        ([{"action": "start", "result": "ok"}], True),
        ([{"action": "logs_restored", "result": "ok"}], False),
        ([restored("logs/history")], False),
        ([restored("logs", "logs/management.log")], True),
    ],
)
def test_reason_is_needed_from_the_first_start(workspace, entries, needed):
    """Until the container has started, nobody has to explain the scope.

    Case: a reason is asked for filling in the template, or never.
    Affects: core.scope_versions.find_change
    How: a recorded version, and then nothing, a stop, a failed start and a start. Also logs
        that were deleted: without the previous lines, it may have been started.
    """
    recorded(workspace, OLD)
    write_log(workspace, *entries)
    assert scope_versions.find_change(workspace, NEW).needs_reason == needed


@pytest.mark.parametrize(
    "line",
    [
        "{",
        "[" * 100_000,
        "3",
        {"action": "scope", "result": "ok"},
        {"action": "scope", "result": "ok", "detail": "x"},
        {"action": "scope", "result": "ok", "detail": {"sha256": "../../engagement"}},
        {"action": ["scope"], "result": "ok"},
    ],
)
def test_strange_lines_in_the_log_are_ignored(workspace, line):
    """A line that cannot be understood does not hide the last version.

    Case: one damaged line prevents starting, or makes hdock read another file.
    Affects: core.journal.entries, core.scope_versions.find_change
    How: a recorded version followed by lines cut off, of other types and with a path.
    """
    recorded(workspace, OLD)
    write_log(workspace, line)
    assert scope_versions.find_change(workspace, OLD) is None


@pytest.mark.parametrize("situation", ["no log", "no copy", "changed copy"])
def test_missing_history_shows_the_whole_scope(workspace, situation):
    """Without the previous version, or if it is not what it was, the scope is shown whole.

    Case: the copy is edited from the container, and the differences hide a target.
    Affects: core.scope_versions.find_change, core.scope_versions.Change
    How: the log deleted, and the copy deleted and edited. Without a log, a reason is needed.
    """
    recorded(workspace, OLD)
    copy = next((workspace / "logs/scope").iterdir())
    if situation == "no log":
        (workspace / "logs/management.log").unlink()
    elif situation == "no copy":
        copy.unlink()
    else:
        copy.write_bytes(NEW)
    change = scope_versions.find_change(workspace, NEW)
    assert change.before is None
    assert change.lines == ("targets: [b]", "window: x")
    assert change.needs_reason == (situation == "no log")


def test_differences_do_not_reach_the_terminal_as_codes(workspace):
    """Control characters are shown, not obeyed.

    Case: a line written from the container deletes from the screen the target it adds.
    Affects: core.scope_versions.Change, core.documents.printable
    How: a comment with an escape sequence, a carriage return and a byte that is not UTF-8.
    """
    recorded(workspace, OLD)
    change = scope_versions.find_change(workspace, OLD + b"# \x1b[2K\r\xff\n")
    assert change.lines[-1] == "+# \\x1b[2K\\r\ufffd"
