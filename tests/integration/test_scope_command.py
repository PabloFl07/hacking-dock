"""`hdock scope`, and what `start` and `shell` do when the scope was changed by hand."""

import hashlib

import pytest

from hdock.core import paths
from hdock.core.errors import JournalError
from hdock.core.process import Result

BASE = "# Agreed by phone.\nschema_version: 1\ntargets:\n  - {type: ip, value: 192.0.2.1}\n"
MORE = BASE + "  - {type: ip, value: 192.0.2.2}\n"
WRONG = BASE + "exluded: []\n"


@pytest.fixture
def scope_file(lab):
    return lab / "scope.yaml"


@pytest.fixture
def started(cli, scope_file):
    """`lab-one`, with BASE as its scope and already started once. Returns its scope."""
    scope_file.write_text(BASE, encoding="utf-8")
    assert cli("start", "lab-one").code == 0
    assert cli("stop", "lab-one").code == 0
    return scope_file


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


@pytest.fixture
def versions(lab, journal_of):
    """The `detail` of each version recorded, in order."""

    def read():
        return [entry["detail"] for entry in journal_of(lab) if entry["action"] == "scope"]

    return read


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def test_new_engagement_has_its_first_version(lab, scope_file, versions, journal_of):
    """`create` records the scope it writes, with an identical copy.

    Case: the first change cannot be compared with anything.
    Affects: core.creation.create, core.scope_versions.keep
    How: a new lab; the copy, its name and its line are checked.
    """
    content = scope_file.read_bytes()
    expected = hashlib.sha256(content).hexdigest()
    copies = list((lab / "logs/scope").iterdir())
    assert [copy.name for copy in copies] == [expected + ".yaml"]
    assert copies[0].read_bytes() == content
    assert versions() == [{"previous": None, "sha256": expected, "reason": None}]
    assert {entry["operator"] for entry in journal_of(lab)} == {"tester"}


def test_scope_is_shown_without_changing_anything(cli, lab, started, snapshot):
    """`hdock scope` shows the scope and succeeds, even if there is a change to record.

    Case: looking at the scope records it, or a script takes a pending change for a mistake.
    Affects: cli.scope, core.readiness.scope_status
    How: with everything recorded, and after a change by hand without a terminal.
    """
    result = cli("scope", "lab-one")
    assert (result.code, result.err) == (0, "")
    assert "192.0.2.1" in result.out
    started.write_text(MORE, encoding="utf-8")
    before = snapshot(lab)
    result = cli("scope", "lab-one")
    assert result.code == 0
    assert "192.0.2.2" in result.out
    assert "not recorded" in result.err
    assert snapshot(lab) == before


def test_mistakes_in_the_scope_are_all_shown(cli, scope_file):
    """A wrong scope exits with 1 and lists everything, without control characters.

    Case: a script goes on with a scope that hdock would reject, or the file takes the terminal.
    Affects: cli.scope
    How: an unknown field, an IP that is not one and escapes, written as YAML allows.
    """
    text = WRONG + 'restrictions: ["\\e[2J"]\nwindow: {hours: "\\e[2J"}\n'
    scope_file.write_text(text.replace("192.0.2.1", "192.0.2.300"), encoding="utf-8")
    result = cli("scope", "lab-one")
    assert result.code == 1
    for expected in ("exluded is unknown", "targets[0].value", "window.hours", str(scope_file)):
        assert expected in result.err
    assert "\x1b" not in result.out + result.err


def test_raw_control_characters_are_not_shown(cli, started):
    """A scope with escapes that YAML rejects does not reach the terminal either.

    Case: the differences are shown as they are when the file cannot be read.
    Affects: cli.scope, core.scope_versions.Change
    How: an escape sequence in a comment, as a byte, once the lab has been started.
    """
    started.write_text(BASE + "# \x1b[2J\n", encoding="utf-8")
    result = cli("scope", "lab-one")
    assert result.code == 1
    assert "\\x1b[2J" in result.err
    assert "\x1b" not in result.out + result.err


def test_template_is_filled_in_without_explanations(cli, scope_file, versions):
    """The first scope is recorded on starting, without asking or showing the template.

    Case: every engagement begins by making up a reason, or reading what is already known.
    Affects: core.engagements.start
    How: the template is replaced by hand and the lab is started from a terminal.
    """
    template = scope_file.read_text(encoding="utf-8")
    scope_file.write_text(BASE, encoding="utf-8")
    shown = cli("scope", "lab-one")
    assert "It will be when the engagement starts" in shown.err
    assert "# What you are authorized" not in shown.err
    result = cli("start", "lab-one", terminal=True)
    assert (result.code, result.err) == (0, "")
    assert versions()[1:] == [
        {"previous": digest(template), "sha256": digest(BASE), "reason": None}
    ]


@pytest.mark.parametrize("command", ["start", "shell"])
@pytest.mark.parametrize("answer", ["Agreed by email\n", " \n", ""])
def test_change_by_hand_is_explained_before_starting(
    cli, podman, monkeypatch, started, versions, command, answer
):
    """After the first start, a change is shown and its reason is asked for.

    Case: a target is added by hand and tested, and nothing says who agreed to it.
    Affects: cli.start, cli.shell, core.readiness.record_scope
    How: a target added by hand; a reason, a blank one and Ctrl+D as answers.
    """
    started.write_text(MORE, encoding="utf-8")
    calls = podman.commands().count("start")
    monkeypatch.setattr("sys.stdout.isatty", lambda: True, raising=False)
    result = cli(command, "lab-one", answers=answer, terminal=True)
    assert "+  - {type: ip, value: 192.0.2.2}" in result.err
    if answer.strip():
        assert result.code == 0
        assert versions()[-1] == {
            "previous": digest(BASE),
            "sha256": digest(MORE),
            "reason": "Agreed by email",
        }
        assert podman.container("lab-one")["State"] == "running"
    else:
        assert result.code == 1
        assert versions()[-1]["sha256"] == digest(BASE)
        assert podman.commands().count("start") == calls


def test_change_by_hand_is_recorded_with_a_command(cli, started, versions):
    """Without a terminal `start` refuses, says how to record the change, and then works.

    Case: a script or the TUI cannot go on in any way.
    Affects: core.engagements.UnrecordedScopeError, core.readiness.record_scope, cli.scope
    How: `start` on a running container too, the command without a reason and with it, twice.
    """
    cli("start", "lab-one")
    started.write_text(MORE, encoding="utf-8")
    result = cli("start", "lab-one")
    assert result.code == 1
    assert "hdock scope lab-one --reason" in result.err
    assert cli("scope", "lab-one", "--reason", " ").code == 2
    assert len(versions()) == 2
    result = cli("scope", "lab-one", "--reason", "Agreed by email")
    assert result.code == 0
    assert "+  - {type: ip, value: 192.0.2.2}" in result.err
    assert versions()[-1]["reason"] == "Agreed by email"
    assert "nothing to record" in cli("scope", "lab-one", "--reason", "Again").out
    assert len(versions()) == 3
    assert cli("start", "lab-one").code == 0


def test_wrong_scope_is_not_recorded(cli, started, versions):
    """A scope with mistakes cannot be recorded by hand.

    Case: a version that never could be used appears as the one that applied.
    Affects: core.readiness.record_scope
    How: a typo in the name of a field.
    """
    started.write_text(WRONG, encoding="utf-8")
    result = cli("scope", "lab-one", "--reason", "Typo")
    assert result.code == 1
    assert "exluded is unknown" in result.err
    assert len(versions()) == 2


def test_scope_of_each_session_can_be_recovered(cli, monkeypatch, lab, scope_file, journal_of):
    """The log and the copies say which scope applied in each shell.

    Case: after three changes, only the last scope is known.
    Affects: core.engagements.open_shell, core.scope_versions
    How: a shell after each of three changes; for each one, the last version before it is read.
    """
    monkeypatch.setattr("sys.stdout.isatty", lambda: True, raising=False)
    texts = [BASE, MORE, BASE + "restrictions: [Only by night]\n"]
    for text in texts:
        scope_file.write_text(text, encoding="utf-8")
        assert cli("shell", "lab-one", answers="Agreed\n", terminal=True).code == 0
    found = []
    for entry in journal_of(lab):
        if entry["action"] == "scope":
            current = entry["detail"]["sha256"]
        elif entry["action"] == "shell_open":
            copy = lab / "logs/scope" / (current + ".yaml")
            found.append(copy.read_text(encoding="utf-8"))
    assert found == texts


def test_edited_scope_is_saved_as_it_was_written(cli, podman, started, editor, versions):
    """`--edit` shows the differences, asks and saves, comments included.

    Case: the comments with what was agreed are lost on saving.
    Affects: cli.scope, core.scope_draft.Draft
    How: a target is added, with the reason as an option; then `start` asks nothing.
    """
    editor.texts = [MORE]
    result = cli("scope", "lab-one", "--edit", "--reason", "More", answers="y\n", terminal=True)
    assert result.code == 0
    assert podman.other_calls[0][:2] == ["ed", "--wait"]
    assert editor.seen == [BASE]
    assert "+  - {type: ip, value: 192.0.2.2}" in result.err
    assert started.read_text(encoding="utf-8") == MORE
    assert versions()[-1] == {"previous": digest(BASE), "sha256": digest(MORE), "reason": "More"}
    assert cli("start", "lab-one").err == ""


def test_mistake_goes_back_to_the_editor(cli, started, editor, versions):
    """With a mistake nothing is saved, and the editor opens again with what was typed.

    Case: a typo loses ten minutes of work, or is saved.
    Affects: cli.scope, core.scope_draft.Draft.check
    How: a typo, Enter to go back, and the right text. The reason is asked for at the end.
    """
    editor.texts = [WRONG, MORE]
    result = cli("scope", "lab-one", "--edit", answers="\ny\nAgreed\n", terminal=True)
    assert result.code == 0
    assert "exluded is unknown" in result.err
    assert editor.seen == [BASE, WRONG]
    assert started.read_text(encoding="utf-8") == MORE
    assert versions()[-1]["reason"] == "Agreed"


@pytest.mark.parametrize(
    ("texts", "answers", "exit_code"),
    [
        ([WRONG], "n\n", 0),
        ([WRONG], "", 0),
        ([MORE], "\n", 0),
        ([MORE], "y\n\n", 0),
        ([MORE], "y\nAgreed\n", 1),
    ],
)
def test_edition_that_is_not_accepted_saves_nothing(
    cli, lab, started, editor, snapshot, texts, answers, exit_code
):
    """Without a yes, a reason and an editor that ends well, nothing changes.

    Case: `:cq` in vim, or a no, leaves the new scope in place.
    Affects: cli.scope, core.scope_draft.open_draft
    How: mistakes discarded, with n and Ctrl+D; not confirmed; without a reason; and an editor
        that fails.
    """
    editor.texts = list(texts)
    editor.exit_code = exit_code
    before = snapshot(lab)
    assert cli("scope", "lab-one", "--edit", answers=answers, terminal=True).code == 1
    assert snapshot(lab) == before


def test_interrupted_edition_saves_nothing(cli, lab, started, editor, snapshot):
    """Ctrl+C in the editor changes nothing and leaves no copy.

    Case: the scope of a client stays in a temporary directory.
    Affects: core.scope_draft.open_draft
    How: the editor is interrupted after writing; `editor` checks the directory.
    """

    def interrupt():
        raise KeyboardInterrupt

    editor.texts = [MORE]
    editor.meanwhile = interrupt
    before = snapshot(lab)
    assert cli("scope", "lab-one", "--edit", terminal=True).code == 130
    assert snapshot(lab) == before


def test_file_changed_while_editing_is_not_overwritten(cli, started, editor, versions):
    """If the file changes during the edition, it stays as it is.

    Case: what was written from another terminal is lost without a warning.
    Affects: core.scope_draft.Draft.save
    How: the file is written while the editor is open.
    """
    other = BASE + "# Mine\n"
    editor.texts = [MORE]
    editor.meanwhile = lambda: started.write_text(other, encoding="utf-8")
    result = cli("scope", "lab-one", "--edit", answers="y\nAgreed\n", terminal=True)
    assert result.code == 1
    assert "was changed meanwhile" in result.err
    assert started.read_text(encoding="utf-8") == other
    assert len(versions()) == 2


@pytest.mark.parametrize(
    ("by_hand", "edited", "saved", "recorded"),
    [(BASE, None, False, 2), (MORE, None, True, 3), (MORE, BASE, True, 2)],
)
def test_edition_together_with_a_change_by_hand(
    cli, started, editor, versions, by_hand, edited, saved, recorded
):
    """The edition counts from the version recorded last, not from the file.

    Case: opening the editor hides a change by hand, or undoing it asks for a reason.
    Affects: core.scope_draft.Draft, cli.scope
    How: nothing changed; a change by hand and nothing in the editor; and one that is undone.
    """
    started.write_text(by_hand, encoding="utf-8")
    editor.texts = [edited]
    result = cli("scope", "lab-one", "--edit", answers="y\nAgreed\n", terminal=True)
    assert result.code == 0
    assert ("scope saved" in result.out) == saved
    assert ("has not changed" in result.out) != saved
    assert started.read_text(encoding="utf-8") == (edited or by_hand)
    assert len(versions()) == recorded
    assert cli("start", "lab-one").code == 0


def test_incomplete_audit_can_be_saved(cli, image, workspaces, editor):
    """`--edit` saves an audit without its window, says what is missing, and it does not start.

    Case: the scope cannot be filled in little by little.
    Affects: cli.scope, core.scope.check
    How: an audit just created; no reason is asked for, because it has never started.
    """
    cli("create", "acme-web", "--modes", "light", "--type", "audit")
    editor.texts = [BASE]
    result = cli("scope", "acme-web", "--edit", answers="y\n", terminal=True)
    assert result.code == 0
    assert "window.days is required" in result.err
    assert "What is the reason" not in result.err
    assert (workspaces / "acme-web/scope.yaml").read_text(encoding="utf-8") == BASE
    result = cli("start", "acme-web")
    assert result.code == 1
    assert "window.days is required" in result.err
    result = cli("scope", "acme-web")
    assert result.code == 1
    assert "192.0.2.1" in result.out


@pytest.mark.parametrize("missing", ["terminal", "EDITOR", "XDG_RUNTIME_DIR"])
def test_edition_says_what_it_needs(cli, monkeypatch, lab, editor, snapshot, missing):
    """Without a terminal, an editor or a private directory, the error says which.

    Case: the copy ends up on the disk, or the command waits for nobody.
    Affects: cli.scope, core.scope_draft.open_draft
    How: each of them missing.
    """
    if missing != "terminal":
        monkeypatch.delenv(missing)
    before = snapshot(lab)
    result = cli("scope", "lab-one", "--edit", terminal=missing != "terminal")
    assert result.code in (1, 2)
    assert missing in result.err
    assert editor.seen == []
    assert snapshot(lab) == before


def test_unlogged_edition_is_noticed_on_starting(cli, monkeypatch, started, editor):
    """If the change is saved but not logged, the next start asks about it.

    Case: with the disk full, a scope is used that nobody recorded.
    Affects: core.scope_draft.Draft.save, core.engagements.start
    How: writing to the log fails only during the edition.
    """

    def fail(*args):
        raise JournalError("Cannot write to the log")

    editor.texts = [MORE]
    with monkeypatch.context() as patch:
        patch.setattr("hdock.core.journal.record", fail)
        result = cli("scope", "lab-one", "--edit", answers="y\nMore\n", terminal=True)
    assert result.code == 1
    assert "was saved, but it was not logged" in result.err
    assert started.read_text(encoding="utf-8") == MORE
    assert "not recorded" in cli("start", "lab-one").err


@pytest.mark.parametrize("name", ["logs", "logs/scope", "logs/management.log"])
def test_logs_changed_for_a_link_stop_everything(cli, podman, lab, isolated_home, name):
    """With a link in the logs, the engagement does not start and nothing is written outside.

    Case: from the container, the log is sent to a file of the user's.
    Affects: core.journal.record, core.scope_versions.keep, core.engagements.start
    How: each one changed for a link to a copy, with a change by hand to record.
    """
    outside = isolated_home / "outside"
    (lab / name).rename(outside)
    (lab / name).symlink_to(outside)
    (lab / "scope.yaml").write_text(BASE, encoding="utf-8")

    def contents():
        found = [outside, *outside.rglob("*")]
        return {path: path.read_bytes() for path in found if path.is_file()}

    before = contents()
    result = cli("start", "lab-one")
    assert result.code == 1
    assert str(lab / name) in result.err
    assert contents() == before
    podman.container("lab-one")["State"] = "running"
    result = cli("stop", "lab-one")
    assert (result.code, contents()) == (1, before)
    podman.container("lab-one")["State"] = "created"
    assert podman.container("lab-one")["State"] == "created"


def test_scope_does_not_need_a_container(cli, podman, started, versions):
    """Without a container, the scope can still be shown and recorded.

    Case: the documentation of an engagement cannot be finished after deleting its container.
    Affects: core.readiness.scope_status
    How: the container is deleted and the scope changed by hand.
    """
    assert cli("rm", "lab-one", "--yes").code == 0
    started.write_text(MORE, encoding="utf-8")
    assert cli("scope", "lab-one").code == 0
    assert cli("scope", "lab-one", "--reason", "Agreed").code == 0
    assert versions()[-1]["sha256"] == digest(MORE)
