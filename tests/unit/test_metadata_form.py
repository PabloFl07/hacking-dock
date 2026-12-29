"""The form with the data of an engagement: what is typed, and what it means."""

from dataclasses import replace
from datetime import date, datetime

import pytest

from hdock.core import metadata, metadata_form
from hdock.core.metadata import Authorization, Engagement, Kind
from hdock.core.metadata_changes import Current
from hdock.core.metadata_form import Form, FormError, Saved

MOMENT = datetime.fromisoformat("2026-12-24T16:11:03+01:00")
AUDIT = Engagement(
    id="acme-web",
    description="Web\nand mail",
    created_at=MOMENT,
    image_tag="hdock:light-2026.12.24",
    image_id="sha256:1",
    modes=("light",),
    base_digest="sha256:2",
    image_built_at=MOMENT,
    kind=Kind.AUDIT,
    client="ACME (made up)",
    start=date(2027, 1, 11),
    expected_end=date(2027, 1, 15),
    authorization=Authorization("old.pdf", "9f" * 32, "A. Person", "555 0100"),
    source_ips=("192.0.2.77", "2001:db8::1"),
)


@pytest.fixture
def saved(monkeypatch, tmp_path):
    """Saves a form. Returns the engagement that would be in the file, or None if unchanged."""
    workspace = tmp_path / "acme-web"
    workspace.mkdir()
    metadata.write(workspace, AUDIT)
    current = Current(workspace, metadata.load(workspace))
    contents = []
    monkeypatch.setattr(
        "hdock.core.metadata_changes.save", lambda current, content: contents.append(content)
    )

    def save(form):
        result = metadata_form.save(current, form)
        assert result == Saved(changed=bool(contents))
        if not contents:
            return None
        return metadata.check(contents.pop(), "acme-web").engagement

    return save


def test_form_shows_what_there_is():
    """Each field is in its place, in a single line, and what is not known is empty.

    Case: the user sees None or a Python tuple, and saves it.
    Affects: core.metadata_form.of
    How: an audit with a description of two lines and no MACs.
    """
    assert metadata_form.of(AUDIT) == Form(
        description="Web and mail",
        client="ACME (made up)",
        start="2027-01-11",
        expected_end="2027-01-15",
        document="",
        signer="A. Person",
        emergency_contact="555 0100",
        source_ips="192.0.2.77, 2001:db8::1",
        source_macs="",
    )


def test_untouched_form_changes_nothing(saved):
    """Saving the form as it was shown leaves the file alone, and so does each field.

    Case: opening the form and saving it joins the lines of the description, and logs a change.
    Affects: core.metadata_form.save
    How: the form as it is, and then with another client: the description keeps its two lines.
    """
    form = metadata_form.of(AUDIT)
    assert saved(form) is None
    assert saved(replace(form, client="Other")) == replace(AUDIT, client="Other")


def test_every_field_can_be_changed(saved, tmp_path):
    """What is typed in each field reaches its own, and a new document replaces the old one.

    Case: the signer ends up as the contact, or the hash is the one of the previous document.
    Affects: core.metadata_form.save
    How: every field with other data, and a document in quotes with spaces in its name.
    """
    document = tmp_path / "signed papers.pdf"
    document.write_bytes(b"Signed")
    form = Form(
        description=" Mail ",
        client="Other",
        start="2027-02-01",
        expected_end="2027-02-01",
        document="'{}'".format(document),
        signer="B. Person",
        emergency_contact="555 0199",
        source_ips="198.51.100.7 203.0.113.9",
        source_macs="00:00:5e:00:53:01,",
    )
    assert saved(form) == replace(
        AUDIT,
        description="Mail",
        client="Other",
        start=date(2027, 2, 1),
        expected_end=date(2027, 2, 1),
        authorization=Authorization(
            document="signed papers.pdf",
            sha256="08251562b3407a16f7b71d43a4b305003a39986040eb2935e76e2b12b426d66c",
            signer="B. Person",
            emergency_contact="555 0199",
        ),
        source_ips=("198.51.100.7", "203.0.113.9"),
        source_macs=("00:00:5e:00:53:01",),
    )


def test_fields_can_be_emptied(saved):
    """An empty field deletes its data, except the document, which stays.

    Case: the authorization is lost by saving the form without choosing the document again.
    Affects: core.metadata_form.save
    How: every field empty or with spaces.
    """
    found = saved(Form(client="  "))
    assert (found.description, found.client, found.start, found.expected_end) == (
        "",
        None,
        None,
        None,
    )
    assert found.authorization == Authorization("old.pdf", "9f" * 32)
    assert (found.source_ips, found.source_macs) == ((), ())


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"start": "11/01/2027"}, {"start": "Write the date like"}),
        ({"start": "2027-01-16"}, {"expected_end": "2027-01-15 is before 2027-01-16"}),
        ({"start": "x", "expected_end": "2027-01-01"}, {"start": "Write the date like"}),
        ({"document": "/missing/a.pdf"}, {"document": "There is no file /missing/a.pdf"}),
        ({"source_ips": "192.0.2.1, 192.0.2"}, {"source_ips": "'192.0.2' is not an IP address"}),
        ({"source_macs": "zz"}, {"source_macs": "'zz' is not a MAC address"}),
        ({"client": "a\x1bb"}, {"client": "control characters"}),
        (
            {"start": "x", "source_ips": "y", "signer": "Other"},
            {"start": "Write the date like", "source_ips": "is not an IP address"},
        ),
    ],
)
def test_mistakes_are_told_by_field(saved, changes, expected):
    """Everything that is wrong is told at once, each in its field, and nothing is saved.

    Case: correcting one date reveals the next mistake, or part of the form is saved.
    Affects: core.metadata_form.save, core.metadata_form.FormError
    How: one or several wrong fields in a complete audit.
    """
    with pytest.raises(FormError) as raised:
        saved(replace(metadata_form.of(AUDIT), **changes))
    assert raised.value.problems.keys() == expected.keys()
    for name, text in expected.items():
        assert text in raised.value.problems[name]
