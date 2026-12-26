import json
from datetime import datetime, timedelta, timezone

import pytest

import hdock
from hdock.core import journal
from hdock.core.errors import JournalError


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    (tmp_path / "logs").mkdir()
    zone = timezone(timedelta(hours=1))
    moment = datetime(2026, 12, 22, 13, 40, 0, 987654, tzinfo=zone)
    monkeypatch.setattr(journal, "_now", lambda: moment)
    monkeypatch.setattr(hdock, "version", lambda: "0.0.1")
    return tmp_path


def read_lines(workspace):
    return (workspace / "logs/management.log").read_text(encoding="utf-8").splitlines()


def test_records_are_appended_in_order(workspace):
    """Each action adds a line and keeps the earlier ones.

    Case: a new action overwrites the log and traceability is lost.
    Affects: core.journal.record
    How: two actions in a row with a fixed clock.
    """
    journal.record(workspace, "create", "ok", {"image": "hdock:light-2026.12.22"})
    journal.record(workspace, "start", "error", {})
    assert read_lines(workspace) == [
        '{"ts":"2026-12-22T13:40:00+01:00","action":"create","result":"ok",'
        '"operator":"tester","version":"0.0.1","detail":{"image":"hdock:light-2026.12.22"}}',
        '{"ts":"2026-12-22T13:40:00+01:00","action":"start","result":"error",'
        '"operator":"tester","version":"0.0.1","detail":{}}',
    ]


def test_special_characters_stay_in_one_line(workspace):
    """A detail with line breaks or quotes takes up a single line.

    Case: a multi-line Podman message breaks the format of the log.
    Affects: core.journal.record
    How: detail with a non-ASCII letter, quotes and line breaks; it is read back as JSON.
    """
    detail = {"message": 'café "x"\nsecond\r\nline'}
    journal.record(workspace, "create", "error", detail)
    lines = read_lines(workspace)
    assert len(lines) == 1
    assert json.loads(lines[0])["detail"] == detail


def test_missing_logs_dir_is_reported_and_not_created(tmp_path):
    """If the logs directory is missing, it warns instead of creating it.

    Case: someone deletes logs/ and the log starts from scratch without anyone noticing.
    Affects: core.journal.record
    How: workspace without logs/.
    """
    with pytest.raises(JournalError, match="management.log"):
        journal.record(tmp_path, "start", "ok", {})
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(("action", "result"), [("erase", "ok"), ("start", "fine")])
def test_unknown_values_are_not_written(workspace, action, result):
    """Only the expected actions and results are logged.

    Case: a typo in the code leaves actions nobody finds later when filtering.
    Affects: core.journal.record
    How: an action and a result that do not exist.
    """
    with pytest.raises(ValueError, match="Unknown"):
        journal.record(workspace, action, result, {})
    assert not (workspace / "logs/management.log").exists()


def test_clock_includes_time_zone():
    """The time in the log carries the host's time zone.

    Case: times without a zone, which cannot be compared with those in commands.jsonl.
    Affects: core.journal._now
    How: the real time is requested and its zone is checked.
    """
    assert journal._now().utcoffset() is not None
