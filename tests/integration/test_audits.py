"""Audits: creating them, completing them, and what prevents working without permission."""

import hashlib
from pathlib import Path

import pytest
import yaml

SCOPE = """\
# Agreed by email.
schema_version: 1
targets:
  - {type: cidr, value: 192.0.2.0/24}
window: {days: [tue], hours: "09:00-14:00", timezone: Europe/Madrid}
"""
# The clock is at 2026-12-22.
ANSWERS = ["ACME (made up)", "2026-12-21", "2026-12-23", "A. Person, manager", "555 0100"]


@pytest.fixture
def prepared(isolated_home):
    file = isolated_home / "prepared.yaml"
    file.write_text(SCOPE, encoding="utf-8")
    return file


@pytest.fixture
def audit(cli, image, workspaces):
    """Creates `acme-web`, an audit. Returns the outcome; the workspace is `audit.path`."""

    def create(*options, answers=(), terminal=True):
        text = "".join(answer + "\n" for answer in answers)
        args = ["create", "acme-web", "--modes", "light", "--type", "audit", *options]
        return cli(*args, answers=text, terminal=terminal)

    create.path = workspaces / "acme-web"
    return create


def metadata_of(workspace):
    return yaml.safe_load((workspace / "engagement.yaml").read_text(encoding="utf-8"))


def test_complete_audit_starts(cli, podman, audit, document, prepared):
    """With its data, its document and its scope, an audit starts without editing anything.

    Case: something that was answered is not stored, or is asked for again on starting.
    Affects: cli.create, core.creation.create, core.engagements.start
    How: the document and the scope as options, and the rest answered.
    """
    result = audit("--authorization", str(document), "--scope", str(prepared), answers=ANSWERS)
    assert result.code == 0
    assert "Signed authorization" not in result.err
    assert "Warning" not in result.err
    content = metadata_of(audit.path)
    assert content["client"] == "ACME (made up)"
    assert [str(content["dates"][key]) for key in ("start", "expected_end")] == ANSWERS[1:3]
    assert content["authorization"] == {
        "document": "signed papers.pdf",
        "sha256": hashlib.sha256(b"Signed").hexdigest(),
        "signer": "A. Person, manager",
        "emergency_contact": "555 0100",
    }
    assert (audit.path / "scope.yaml").read_bytes() == prepared.read_bytes()
    result = cli("start", "acme-web")
    assert (result.code, result.err) == (0, "")
    assert podman.container("acme-web")["State"] == "running"


def test_document_stays_out_of_the_workspace(audit, document):
    """Neither the document nor where it is reaches the workspace.

    Case: the container can read the contract with the client.
    Affects: core.metadata.identify_document
    How: the path is typed as an answer; it is looked for in every file.
    """
    answers = ["", "", "", str(document), "", ""]
    assert audit(answers=answers).code == 0
    assert metadata_of(audit.path)["authorization"]["document"] == document.name
    for file in audit.path.rglob("*"):
        if file.is_file():
            content = file.read_bytes()
            assert b"Signed" not in content
            assert str(document.parent).encode() not in content


@pytest.mark.parametrize("terminal", [True, False])
def test_incomplete_audit_is_created_and_explained(cli, podman, audit, terminal):
    """An audit can be created without its data, and it says what is missing and where.

    Case: a script waits forever for an answer, or the user finds out what was missing on the
        day of the audit.
    Affects: cli.create, core.readiness.validate
    How: Enter to every question, and no terminal; then `start`, which says the same.
    """
    answers = [""] * 6
    if not terminal:
        answers = []
    created = audit(answers=answers, terminal=terminal)
    assert created.code == 0
    assert ("Client:" in created.err) == terminal
    started = cli("start", "acme-web")
    assert started.code == 1
    for result in (created, started):
        for expected in (
            str(audit.path / "engagement.yaml"),
            "client is required",
            "authorization.document is required",
            "authorization.sha256 is required",
            "authorization.signer is required",
            "authorization.emergency_contact is required",
            "dates.start is required",
            "dates.expected_end is required",
            str(audit.path / "scope.yaml"),
            "targets must have at least one",
            "window.days is required",
        ):
            assert expected in result.err
    assert podman.container("acme-web")["State"] == "created"
    assert "start" not in podman.commands()


def test_audit_is_completed_by_hand(cli, audit):
    """After filling in both files with an editor, the audit starts.

    Case: the fields are not in the file, and the user has to guess their names.
    Affects: core.metadata.write, core.engagements.start
    How: each empty field that `create` left is replaced as text, as an editor would.
    """
    audit(terminal=False)
    file = audit.path / "engagement.yaml"
    text = file.read_text(encoding="utf-8")
    for field, value in (
        ("client", "ACME"),
        ("start", "2026-12-21"),
        ("expected_end", "2026-12-23"),
        ("document", "signed.pdf"),
        ("sha256", "9f" * 32),
        ("signer", "A. Person"),
        ("emergency_contact", "555 0100"),
    ):
        assert text.count(field + ": null\n") == 1
        text = text.replace(field + ": null\n", field + ": " + value + "\n")
    assert "  ips: []\n  macs: []\n" in text
    file.write_text(text, encoding="utf-8")
    (audit.path / "scope.yaml").write_text(SCOPE, encoding="utf-8")
    result = cli("start", "acme-web")
    assert (result.code, result.err) == (0, "")


def test_wrong_answers_are_asked_again(audit, document):
    """A date or a path that is not valid is asked again, without losing the rest.

    Case: a typo in the fifth question means answering all of them again.
    Affects: cli.create, core.metadata.parse_day, core.metadata.identify_document
    How: a date in another format, an end before the start and a missing file, each followed by
        a valid answer.
    """
    answers = ["ACME", "21/12/2026", "2026-12-21", "2026-12-20", "2026-12-23"]
    answers += [str(document) + "x", str(document), "", ""]
    result = audit(answers=answers)
    assert result.code == 0
    assert "2026-12-20 is before 2026-12-21" in result.err
    assert "There is no file" in result.err
    content = metadata_of(audit.path)
    assert str(content["dates"]["start"]) == "2026-12-21"
    assert str(content["dates"]["expected_end"]) == "2026-12-23"
    assert content["authorization"]["document"] == document.name


def test_options_avoid_their_questions(cli, audit, document):
    """What is given as an option is stored and not asked.

    Case: a script fills in the client, and hdock waits for somebody to type it again.
    Affects: cli.create
    How: every option there is, so that only the signer and the contact are asked for.
    """
    result = audit(
        *("--client", "ACME", "--start", "2026-12-21", "--end", "2026-12-23"),
        *("--authorization", str(document)),
        answers=["A. Person", "555 0100"],
    )
    assert result.code == 0
    for question in ("Client:", "Start date", "Expected end", "Signed authorization"):
        assert question not in result.err
    assert "Who signs it" in result.err
    content = metadata_of(audit.path)
    assert content["client"] == "ACME"
    assert [str(content["dates"][key]) for key in ("start", "expected_end")] == ANSWERS[1:3]
    assert content["authorization"]["signer"] == "A. Person"
    assert content["authorization"]["emergency_contact"] == "555 0100"


def test_start_is_checked_against_the_given_end(audit):
    """With the end as an option, a start after it is asked again.

    Case: the audit is created with its dates the wrong way round.
    Affects: cli.create, core.metadata.parse_day
    How: `--end` alone; the first answer for the start is a day later.
    """
    answers = ["", "2026-12-24", "2026-12-23", "", "", ""]
    result = audit("--end", "2026-12-23", answers=answers)
    assert result.code == 0
    assert "2026-12-24 is after 2026-12-23" in result.err
    assert "Expected end" not in result.err
    dates = metadata_of(audit.path)["dates"]
    assert str(dates["start"]) == str(dates["expected_end"]) == "2026-12-23"


@pytest.mark.parametrize("written", ["'{}'", '"{}"', "{}"])
def test_dragged_document_is_accepted(audit, document, written):
    """The path of the document can come as a terminal writes it when a file is dragged there.

    Case: the path arrives in quotes and hdock says that the file does not exist.
    Affects: cli.create, core.typed_paths.parse
    How: a path with a space, in both kinds of quotes and with the space escaped.
    """
    path = written.format(document)
    if written == "{}":
        path = path.replace(" ", "\\ ")
    result = audit(answers=["", "", "", path, "", ""])
    assert "There is no file" not in result.err
    assert metadata_of(audit.path)["authorization"]["document"] == document.name


@pytest.mark.parametrize(
    ("options", "code", "reason"),
    [
        (["--authorization", "{home}/missing.pdf"], 1, "There is no file"),
        (["--authorization", "{home}"], 1, "There is no file"),
        (["--scope", "{home}/missing.yaml"], 1, "it is missing"),
        (["--scope", "{home}/wrong.yaml"], 1, "exluded is unknown"),
        (["--type", "lab", "--authorization", "{home}/wrong.yaml"], 2, "only for audits"),
        (["--type", "lab", "--client", "ACME"], 2, "--client is only for audits"),
        (["--type", "lab", "--start", "2026-12-21"], 2, "--start is only for audits"),
        (["--type", "lab", "--end", "2026-12-21"], 2, "--end is only for audits"),
        (["--start", "21/12/2026"], 2, "Write the date like"),
        (["--start", "2026-12-21", "--end", "2026-12-20"], 2, "is before 2026-12-21"),
        (["--client", "a\x1bb"], 2, "control characters"),
        (["--type", "real"], 2, "real"),
    ],
)
def test_wrong_options_create_nothing(cli, podman, audit, isolated_home, options, code, reason):
    """If an option is not valid, nothing is asked and nothing is created.

    Case: an audit is left with another scope than the one agreed, or the mistake is told after
        answering everything.
    Affects: cli.create, core.scope.read_prepared, core.metadata.identify_document
    How: files that do not exist or are not valid, the data of an audit for a lab, wrong dates
        and another type.
    """
    (isolated_home / "wrong.yaml").write_text(SCOPE + "exluded: []\n", encoding="utf-8")
    result = audit(*[option.format(home=isolated_home) for option in options])
    assert result.code == code
    assert reason in result.err
    assert "Client:" not in result.err
    assert not audit.path.exists()
    assert podman.containers == []


def test_taken_id_is_told_before_asking(audit):
    """With an ID in use, nothing is asked.

    Case: six answers are typed to find out that the name was taken.
    Affects: cli.create, core.creation.check_available
    How: the same audit twice.
    """
    audit(terminal=False)
    result = audit()
    assert result.code == 1
    assert "already exists" in result.err
    assert "Client:" not in result.err


def test_interrupted_questions_leave_nothing(audit, podman, monkeypatch):
    """Ctrl+C during the questions creates nothing.

    Case: a half-made audit takes the name.
    Affects: cli.create
    How: Ctrl+C in the first question.
    """

    def interrupt():
        raise KeyboardInterrupt

    monkeypatch.setattr("builtins.input", interrupt)
    assert audit().code == 130
    assert not audit.path.exists()
    assert podman.containers == []


def test_prepared_scope_can_be_incomplete_and_in_a_lab(cli, image, workspaces, isolated_home):
    """`--scope` works for a lab, through a link and `~`, and does not need to be complete.

    Case: a scope without its hours is rejected although they can be added later.
    Affects: core.scope.read_prepared
    How: a link in the home directory to a scope with only a target and a comment.
    """
    text = "# Mine\nschema_version: 1\ntargets: [{type: ip, value: 192.0.2.1}]\n"
    (isolated_home / "real.yaml").write_text(text, encoding="utf-8")
    (isolated_home / "link.yaml").symlink_to(isolated_home / "real.yaml")
    args = ["create", "lab-one", "--modes", "light", "--scope", str(Path("~/link.yaml"))]
    assert cli(*args).code == 0
    copied = workspaces / "lab-one/scope.yaml"
    assert not copied.is_symlink()
    assert copied.read_text(encoding="utf-8") == text


def test_mistake_in_the_scope_stops_a_lab(cli, podman, lab, journal_of):
    """A lab does not start with a wrong scope, but it can be stopped.

    Case: a typo leaves the lab without exclusions and nobody notices.
    Affects: core.engagements.start, core.engagements.stop
    How: a running lab; the typo is added and `start` is repeated, which now fails too.
    """
    assert cli("start", "lab-one").err == ""
    with (lab / "scope.yaml").open("a", encoding="utf-8") as file:
        file.write("exluded: []\n")
    result = cli("start", "lab-one")
    assert result.code == 1
    assert "exluded is unknown" in result.err
    assert cli("stop", "lab-one").code == 0
    assert [entry["action"] for entry in journal_of(lab)] == [
        "create",
        "scope",
        "start",
        "stop",
    ]


@pytest.mark.parametrize(
    ("days", "warning"),
    [
        (-2, "does not begin until 2026-12-21"),
        (-1, None),
        (1, None),
        (2, "expected to end on 2026-12-23"),
    ],
)
def test_working_outside_the_dates_is_warned_and_logged(
    cli, monkeypatch, clock, audit, document, prepared, journal_of, days, warning
):
    """Outside the agreed dates, `start` and `shell` warn, go on, and leave it in the log.

    Case: work goes on a day after the authorization ended and nothing shows it.
    Affects: core.engagements.start, core.engagements.open_shell, cli.shell
    How: the day before, the first, the last and the day after; the container is stopped for
        `start` and running for `shell`.
    """
    audit("--authorization", str(document), "--scope", str(prepared), answers=ANSWERS)
    clock.advance(days=days)
    started = cli("start", "acme-web")
    monkeypatch.setattr("sys.stdout.isatty", lambda: True, raising=False)
    opened = cli("shell", "acme-web", terminal=True)
    for result in (started, opened):
        assert result.code == 0
        assert ("Warning" in result.err) == (warning is not None)
        assert (warning or "") in result.err
    expected = None
    if warning is not None:
        expected = "2026-12-21/2026-12-23"
    entries = {entry["action"]: entry["detail"] for entry in journal_of(audit.path)}
    for action in ("start", "shell_open"):
        assert entries[action].get("outside_dates") == expected
    assert "outside_dates" not in entries["shell_close"]
