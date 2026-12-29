"""`hdock edit`: changing the details of an engagement, and the record of each change."""

import hashlib

import pytest
import yaml

from hdock.core.errors import JournalError

NEW_IMAGE = "hdock:light-2030.01.01"


@pytest.fixture
def audit(cli, image, workspaces):
    """`acme-web`, an audit without its data. Returns its `engagement.yaml`, with a comment."""
    assert cli("create", "acme-web", "--modes", "light", "--type", "audit").code == 0
    file = workspaces / "acme-web/engagement.yaml"
    text = file.read_text(encoding="utf-8")
    file.write_text("# Agreed by phone.\n" + text, encoding="utf-8")
    return file


@pytest.fixture
def edits(audit, journal_of):
    """The `detail` of each change of the data that was logged, in order."""

    def read():
        entries = journal_of(audit.parent)
        return [entry["detail"] for entry in entries if entry["action"] == "edit"]

    return read


def changed(file, *pairs):
    """The text of the file with each first text replaced by the second one."""
    text = file.read_text(encoding="utf-8")
    for before, after in pairs:
        assert text.count(before) == 1
        text = text.replace(before, after)
    return text


def test_edited_data_is_saved_as_it_was_written(cli, audit, editor, edits):
    """`edit` shows the differences, asks and saves, comments included, and logs what changes.

    Case: after changing the dates of an audit, nobody knows which ones had been agreed.
    Affects: cli.edit, core.metadata_changes.save
    How: a client and a start; then another client. Something is still missing, which is told,
        and the audit does not start.
    """
    first = changed(audit, ("client: null", "client: ACME"), ("start: null", "start: 2027-01-11"))
    second = first.replace("ACME", "Other")
    editor.texts = [first, second]
    result = cli("edit", "acme-web", answers="y\n", terminal=True)
    assert (result.code, result.out) == (0, "acme-web: details saved\n")
    assert "+client: ACME" in result.err
    assert "authorization.signer is required" in result.err
    assert audit.read_text(encoding="utf-8") == first
    assert first.startswith("# Agreed by phone.\n")
    assert cli("edit", "acme-web", answers="y\n", terminal=True).code == 0
    assert edits() == [
        {
            "changes": {
                "client": {"before": None, "after": "ACME"},
                "dates.start": {"before": None, "after": "2027-01-11"},
            }
        },
        {"changes": {"client": {"before": "ACME", "after": "Other"}}},
    ]
    result = cli("start", "acme-web")
    assert result.code == 1
    assert "authorization.signer is required" in result.err


@pytest.mark.parametrize(
    ("before", "after", "reason"),
    [
        ("type: audit", "type: lab", "type is only changed by hdock. It was 'audit'"),
        ("status: open", "status: closed", "status is only changed by hdock"),
        ("closed: null", "closed: 2027-01-11T10:00:00+01:00", "dates.closed is only changed"),
        ("tag: hdock:light-2026.12.22", "tag: " + NEW_IMAGE, "image.tag is only changed"),
        ("  - light\n", "  - ad\n", "image.modes is only changed by hdock. It was [light]"),
        ("created: '2026", "created: '2025", "dates.created is only changed"),
        ("id: acme-web", "id: other", "the directory is"),
        ("schema_version: 2", "schema_version: 3", "schema_version must be 2"),
        ("  start: null", "  start: 2028-01-01", "dates.expected_end is before the start"),
        ("ips: []", "ips: [192.0.2]", "source.ips has one that is not valid"),
        ("  start: null", "  start: tomorrow", "dates.start must be a date"),
    ],
)
def test_mistake_goes_back_to_the_editor(cli, audit, editor, edits, before, after, reason):
    """What is wrong, or belongs to hdock, is not saved, and what was typed is still there.

    Case: with another image in the file, the container is created again with other tools.
    Affects: cli.edit, core.metadata_changes.Draft.check
    How: one mistake at a time, with an end date already in the file; Enter opens the editor
        again, and then it is discarded.
    """
    start = changed(audit, ("expected_end: null", "expected_end: 2027-06-01"))
    audit.write_text(start, encoding="utf-8")
    wrong = changed(audit, (before, after))
    editor.texts = [wrong, None]
    result = cli("edit", "acme-web", answers="\nn\n", terminal=True)
    assert result.code == 1
    assert reason in result.err
    assert editor.seen == [start, wrong]
    assert audit.read_text(encoding="utf-8") == start
    assert edits() == []


@pytest.mark.parametrize(("answers", "exit_code"), [("\n", 0), ("n\n", 0), ("", 0), ("y\n", 1)])
def test_edition_that_is_not_accepted_saves_nothing(
    cli, audit, editor, snapshot, answers, exit_code
):
    """Without a yes and an editor that ends well, nothing changes.

    Case: `:cq` in vim, or a no, leaves the new data in place.
    Affects: cli.edit, core.metadata_changes.open_draft
    How: Enter, n, Ctrl+D and an editor that fails.
    """
    editor.texts = [changed(audit, ("client: null", "client: ACME"))]
    editor.exit_code = exit_code
    before = snapshot(audit.parent)
    assert cli("edit", "acme-web", answers=answers, terminal=True).code == 1
    assert snapshot(audit.parent) == before


@pytest.mark.parametrize("cause", ["interrupted", "changed", "deleted"])
def test_edition_that_cannot_end_saves_nothing(cli, audit, editor, edits, cause):
    """Ctrl+C, or a file that changes meanwhile, leave everything as it is.

    Case: what was written from another terminal is lost without a warning.
    Affects: core.metadata_changes.save, core.drafts
    How: each of them while the editor is open; `editor` checks that no copy is left.
    """
    text = audit.read_text(encoding="utf-8")
    editor.texts = [changed(audit, ("client: null", "client: ACME"))]

    def interrupt():
        raise KeyboardInterrupt

    editor.meanwhile = {
        "interrupted": interrupt,
        "changed": lambda: audit.write_text(text + "# Mine\n", encoding="utf-8"),
        "deleted": audit.unlink,
    }[cause]
    result = cli("edit", "acme-web", answers="y\n", terminal=True)
    if cause == "interrupted":
        assert result.code == 130
        assert audit.read_text(encoding="utf-8") == text
    else:
        assert result.code == 1
        assert "was changed meanwhile" in result.err
        assert audit.exists() == (cause == "changed")
    assert edits() == []


def test_comments_alone_are_saved_without_a_record(cli, audit, editor, edits):
    """A change that is not in the data is saved and not logged; without any, nothing is asked.

    Case: the log fills up with changes in which nothing changes.
    Affects: core.metadata_changes.save, cli.edit
    How: another comment, and then an editor that touches nothing.
    """
    text = audit.read_text(encoding="utf-8") + "# Call before 14:00.\n"
    editor.texts = [text, None]
    assert cli("edit", "acme-web", answers="y\n", terminal=True).code == 0
    assert audit.read_text(encoding="utf-8") == text
    result = cli("edit", "acme-web", terminal=True)
    assert (result.code, result.out, result.err) == (0, "acme-web: nothing has changed\n", "")
    assert edits() == []


def test_damaged_file_can_be_fixed(cli, audit, editor, edits):
    """A file that is not even YAML can be opened and fixed, and the log says that it was.

    Case: a typo by hand leaves the engagement unusable, and `edit` refuses to open it.
    Affects: core.metadata_changes.read, core.metadata_changes.save
    How: an open bracket; then a client that is not text, next to a status that must not change.
    """
    text = audit.read_text(encoding="utf-8")
    audit.write_text(text.replace("client: null", "client: ["), encoding="utf-8")
    editor.texts = [text]
    assert cli("edit", "acme-web", answers="y\n", terminal=True).code == 0
    assert audit.read_text(encoding="utf-8") == text
    [detail] = edits()
    assert detail["damaged"]
    assert detail["changes"]["image.tag"] == {"before": None, "after": "hdock:light-2026.12.22"}

    audit.write_text(text.replace("client: null", "client: 7"), encoding="utf-8")
    fixed = text.replace("client: null", "client: '7'")
    editor.texts = [fixed.replace("status: open", "status: closed"), fixed]
    result = cli("edit", "acme-web", answers="\ny\n", terminal=True)
    assert result.code == 0
    assert "status is only changed by hdock" in result.err
    assert edits()[-1] == {
        "changes": {"client": {"before": None, "after": "7"}},
        "damaged": True,
    }


def test_unlogged_change_is_told(cli, monkeypatch, audit, editor):
    """If the data is saved but not logged, the error says it.

    Case: with the disk full, the dates change and there is no trace of it.
    Affects: core.metadata_changes.save
    How: writing to the log fails.
    """

    def fail(*args):
        raise JournalError("Cannot write to the log")

    text = changed(audit, ("client: null", "client: ACME"))
    editor.texts = [text]
    monkeypatch.setattr("hdock.core.journal.record", fail)
    result = cli("edit", "acme-web", answers="y\n", terminal=True)
    assert result.code == 1
    assert "The details were saved, but the change was not logged" in result.err
    assert audit.read_text(encoding="utf-8") == text


def test_logs_changed_for_a_link_stop_the_edition(cli, audit, document, isolated_home):
    """With a link in the logs, the data does not change and nothing is written outside.

    Case: the container sends the log to a file of the user's.
    Affects: core.metadata_changes.save, core.journal.restore
    How: `logs/` changed for a link to an empty directory.
    """
    outside = isolated_home / "outside"
    outside.mkdir()
    logs = audit.parent / "logs"
    logs.rename(isolated_home / "logs")
    logs.symlink_to(outside)
    text = audit.read_text(encoding="utf-8")
    result = cli("edit", "acme-web", "--authorization", str(document))
    assert result.code == 1
    assert str(logs) in result.err
    assert audit.read_text(encoding="utf-8") == text
    assert list(outside.iterdir()) == []


def test_document_can_be_set_without_a_terminal(cli, podman, audit, document, edits):
    """`--authorization` stores the name and the hash of the document, and nothing else changes.

    Case: the papers arrive later, and the hash has to be calculated and copied by hand.
    Affects: cli.edit, core.metadata_changes.set_document
    How: a document, the same one again and another one; without a terminal or an editor.
    """
    before = yaml.safe_load(audit.read_text(encoding="utf-8"))
    podman.calls.clear()
    result = cli("edit", "acme-web", "--authorization", str(document))
    assert (result.code, result.err) == (0, "")
    digest = hashlib.sha256(b"Signed").hexdigest()
    assert result.out == "Now:    signed papers.pdf  SHA-256: {}\n".format(digest)
    after = yaml.safe_load(audit.read_text(encoding="utf-8"))
    before["authorization"].update({"document": "signed papers.pdf", "sha256": digest})
    assert after == before

    result = cli("edit", "acme-web", "--authorization", str(document))
    assert "has not changed" in result.out
    assert len(edits()) == 1
    other = document.with_name("renewed.pdf")
    other.write_bytes(b"Renewed")
    result = cli("edit", "acme-web", "--authorization", str(other))
    assert "Before: signed papers.pdf  SHA-256: " + digest in result.out
    assert "Now:    renewed.pdf  SHA-256: " in result.out
    assert edits()[-1]["changes"]["authorization.document"] == {
        "before": "signed papers.pdf",
        "after": "renewed.pdf",
    }
    assert podman.commands() == []
    for file in audit.parent.rglob("*"):
        if file.is_file():
            content = file.read_bytes()
            assert b"Signed" not in content
            assert str(document.parent).encode() not in content


def test_document_is_only_for_audits(cli, lab, document, snapshot):
    """A lab has no authorization, and saying otherwise is an incorrect use.

    Case: a lab looks like an authorized audit.
    Affects: cli.edit, core.metadata_changes.set_document
    How: `--authorization` on a lab, and a document that does not exist on an audit.
    """
    before = snapshot(lab)
    result = cli("edit", "lab-one", "--authorization", str(document))
    assert result.code == 2
    assert "only audits have an authorization" in result.err
    assert snapshot(lab) == before


def test_damaged_file_does_not_accept_a_document(cli, audit, document):
    """With a damaged file, the document is not changed, and the error says how to fix it.

    Case: what could not be read is deleted on writing the file again.
    Affects: core.metadata_changes.Current.engagement
    How: a client that is a number.
    """
    text = changed(audit, ("client: null", "client: 7"))
    audit.write_text(text, encoding="utf-8")
    result = cli("edit", "acme-web", "--authorization", str(document))
    assert result.code == 1
    assert "client must be text" in result.err
    assert "hdock edit acme-web" in result.err
    assert audit.read_text(encoding="utf-8") == text


@pytest.mark.parametrize("missing", ["terminal", "EDITOR", "XDG_RUNTIME_DIR", "workspace"])
def test_edition_says_what_it_needs(cli, monkeypatch, image, audit, editor, missing):
    """Without a terminal, an editor, a private directory or an engagement, the error says so.

    Case: the copy ends up on the disk, or the command waits for nobody.
    Affects: cli.edit, core.metadata_changes.open_draft
    How: each of them missing.
    """
    name = "acme-web"
    if missing == "workspace":
        name = "acme-app"
    elif missing != "terminal":
        monkeypatch.delenv(missing)
    result = cli("edit", name, terminal=missing != "terminal")
    assert result.code in (1, 2)
    assert missing in result.err
    assert editor.seen == []


def test_data_can_be_edited_at_any_moment(cli, podman, audit, editor, edits):
    """The data can be changed with the container running and without a container.

    Case: the contact changes in the middle of the audit and it has to be stopped.
    Affects: core.metadata_changes.read
    How: a running container, and then none.
    """
    podman.container("acme-web")["State"] = "running"
    editor.texts = [changed(audit, ("client: null", "client: ACME"))]
    assert cli("edit", "acme-web", answers="y\n", terminal=True).code == 0
    podman.containers.clear()
    editor.texts = [changed(audit, ("client: ACME", "client: Other"))]
    assert cli("edit", "acme-web", answers="y\n", terminal=True).code == 0
    assert len(edits()) == 2
