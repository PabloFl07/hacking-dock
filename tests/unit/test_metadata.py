"""`engagement.yaml`: what an audit needs, and what is kept when writing it."""

from copy import deepcopy
from dataclasses import replace
from datetime import datetime

import pytest
import yaml

from hdock.core import metadata
from hdock.core.metadata import Kind, Status

AUDIT = {
    "schema_version": 2,
    "id": "acme-web",
    "type": "audit",
    "client": "ACME (made up)",
    "description": "Web",
    "dates": {
        "created": "2026-12-24T16:11:03+01:00",
        "start": "2027-01-11",
        "expected_end": "2027-01-15",
    },
    "authorization": {
        "document": "authorization.pdf",
        "sha256": "9f" * 32,
        "signer": "A. Person, manager",
        "emergency_contact": "A. Person, 555 0100",
    },
    "source": {"ips": ["192.0.2.77"], "macs": ["00:00:5e:00:53:01"]},
    "image": {
        "tag": "hdock:light-2026.12.24",
        "id": "sha256:1",
        "base_digest": "sha256:2",
        "modes": ["light"],
        "built_at": "2026-12-24T10:02:11+01:00",
    },
    "status": "open",
}


@pytest.fixture
def workspace(tmp_path):
    directory = tmp_path / "acme-web"
    directory.mkdir()
    return directory


@pytest.fixture
def check(workspace):
    """Changes fields of a complete audit, named like `dates.start`. None deletes them."""

    def run(**changes):
        content = deepcopy(AUDIT)
        for name, value in changes.items():
            *tables, key = name.split("__")
            table = content
            for part in tables:
                table = table[part]
            if value is None:
                del table[key]
            else:
                table[key] = value
        (workspace / "engagement.yaml").write_text(yaml.safe_dump(content), encoding="utf-8")
        return metadata.load(workspace)

    return run


def problems(loaded):
    return sorted(problem.field for problem in loaded.report.problems)


def test_complete_audit_is_ready(check):
    """An audit with all its data has no problems, and all of it is read.

    Case: a mandatory field is asked for although it is there, or is read into another one.
    Affects: core.metadata.load
    How: a complete file.
    """
    loaded = check()
    assert (loaded.report.problems, loaded.report.warnings) == ([], [])
    engagement = loaded.engagement
    assert (engagement.kind, engagement.status) == (Kind.AUDIT, Status.OPEN)
    assert engagement.client == "ACME (made up)"
    assert str(engagement.start) == "2027-01-11"
    assert str(engagement.expected_end) == "2027-01-15"
    assert engagement.authorization.signer == "A. Person, manager"
    assert engagement.source_ips == ("192.0.2.77",)
    assert engagement.source_macs == ("00:00:5e:00:53:01",)


def test_everything_missing_is_told_at_once(check):
    """An audit without several fields names them all, and it is not taken as damaged.

    Case: fixing one problem reveals the next one, or `ls` says that an audit still waiting for
        its papers is damaged.
    Affects: core.metadata.load
    How: a missing client, a blank signer, no start and a wrong digest.
    """
    loaded = check(
        client=None, authorization__signer="  ", dates__start=None, authorization__sha256="abc"
    )
    assert loaded.engagement is not None
    assert problems(loaded) == [
        "authorization.sha256",
        "authorization.signer",
        "client",
        "dates.start",
    ]


def test_damage_does_not_hide_what_is_missing(check):
    """With something damaged, what is missing is told too.

    Case: after fixing the date, it turns out that the client was missing.
    Affects: core.metadata.load
    How: a creation date without its zone, a client that is not text and no document.
    """
    loaded = check(dates__created="2026-12-24T16:11:03", client=7, authorization__document=None)
    assert loaded.engagement is None
    assert loaded.kind == Kind.AUDIT
    assert problems(loaded) == ["authorization.document", "client", "dates.created"]


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"dates__expected_end": "2027-01-10"}, "dates.expected_end"),
        ({"dates__start": "2027-02-30"}, "dates.start"),
        ({"dates__start": "2027-01-11T09:00:00+01:00"}, "dates.start"),
        ({"source__ips": ["192.0.2"]}, "source.ips"),
        ({"source__macs": ["00:00"]}, "source.macs"),
        ({"status": "archived"}, "status"),
        ({"image__modes": []}, "image.modes"),
        ({"image": "light"}, "image"),
        ({"authorization": []}, "authorization"),
    ],
)
def test_wrong_values_are_problems(check, changes, field):
    """What is there but makes no sense is a problem in its field, and only there.

    Case: an audit is accepted with an end before its start or an impossible address.
    Affects: core.metadata.load
    How: one wrong value at a time in a complete audit.
    """
    assert problems(check(**changes)) == [field]


def test_dates_can_be_written_without_quotes(workspace, check):
    """The dates of a file written by hand are accepted as YAML reads them.

    Case: only the format that hdock writes works, although the other one looks the same.
    Affects: core.documents.Table
    How: both kinds of dates without quotes.
    """
    check()
    file = workspace / "engagement.yaml"
    file.write_text(file.read_text(encoding="utf-8").replace("'", ""), encoding="utf-8")
    assert "start: 2027-01-11\n" in file.read_text(encoding="utf-8")
    loaded = metadata.load(workspace)
    assert loaded.report.problems == []
    assert loaded.engagement.created_at == datetime.fromisoformat("2026-12-24T16:11:03+01:00")


def test_lab_does_not_need_an_authorization(check):
    """A lab is ready without client, dates or authorization.

    Case: practising needs the paperwork of a client.
    Affects: core.metadata.load
    How: the same file as a lab, without those fields.
    """
    loaded = check(
        type="lab", client=None, authorization=None, dates__start=None, dates__expected_end=None
    )
    assert problems(loaded) == []


def test_writing_keeps_what_hdock_does_not_know(check):
    """Writing the file changes what is asked, and keeps the fields added by hand.

    Case: closing an engagement deletes the user's own notes from the file.
    Affects: core.metadata.rewritten
    How: an unknown field in the first level and another one in a table; then the client is
        changed and the source removed.
    """
    loaded = check(ticket="A-1", dates__review="2027-01-20", source__vpn="yes")
    assert sorted(warning.field for warning in loaded.report.warnings) == [
        "dates.review",
        "source.vpn",
        "ticket",
    ]
    changed = replace(loaded.engagement, client="Other", source_ips=(), source_macs=())
    text = metadata.rewritten(loaded.content, changed)
    assert metadata.check(text, "acme-web").engagement == changed
    content = yaml.safe_load(text)
    assert content["ticket"] == "A-1"
    assert content["dates"]["review"] == "2027-01-20"
    assert content["source"] == {"ips": [], "macs": [], "vpn": "yes"}


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({}, False),
        ({"client": None, "dates__start": None}, False),
        ({"dates__expected_end": "2027-01-10"}, True),
        ({"authorization__sha256": "abc"}, True),
        ({"client": 7}, True),
        ({"schema_version": 1}, True),
    ],
)
def test_missing_is_not_a_mistake(check, changes, expected):
    """What an audit still needs is told apart from what is wrong.

    Case: an audit cannot be filled in little by little, or a wrong date is saved.
    Affects: core.metadata.check
    How: a complete audit, one that lacks data, and several mistakes, damaging the file or not.
    """
    assert check(**changes).has_mistakes == expected


def test_what_can_be_read_of_a_damaged_file_is_known(check):
    """With a damaged field, the others are still read, and it is known which one it was.

    Case: fixing a typo in the client allows changing the image without anyone noticing.
    Affects: core.metadata.check, core.documents.Report.affects
    How: a client that is a number and a list of modes with something that is not text.
    """
    loaded = check(client=7, image__modes=["light", 3])
    assert loaded.engagement is None
    assert loaded.readable.client is None
    assert loaded.readable.image_id == "sha256:1"
    affected = {"client", "image", "image.modes"}
    for field in (*affected, "image.id", "clients", "status"):
        assert loaded.report.affects(field) == (field in affected)
