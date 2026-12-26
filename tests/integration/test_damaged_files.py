"""An engagement whose files were damaged from the container."""

import pytest

import hdock
from hdock.core import paths

# Text of a YAML in quotes: the escape sequence that clears the screen.
ESCAPE = '"a\\e[2J"'


@pytest.fixture
def damage(cli, lab):
    """Creates `lab-two` too, and changes a line of a file of `lab-one`."""
    assert cli("create", "lab-two", "--modes", "light").code == 0

    def change(name, old, new):
        file = lab / name
        text = file.read_text(encoding="utf-8")
        assert text.count(old) == 1
        file.write_text(text.replace(old, new), encoding="utf-8")

    return change


def test_damaged_engagement_does_not_hide_the_others(cli, lab, damage, tmp_path):
    """With a file that breaks the YAML library, the others are listed and that one can go.

    Case: a program in one container leaves every engagement out of reach.
    Affects: core.documents.parse, core.engagements.list_all
    How: a value that does not fit its tag; then `ls`, `start`, `archive` and `rm`.
    """
    damage("engagement.yaml", "status: open", "status: !!bool potato")
    listed = cli("ls")
    assert listed.code == 0
    assert "lab-two" in listed.out
    assert "lab-one" in listed.out
    assert "does not fit its type" in listed.err
    started = cli("start", "lab-one")
    assert started.code == 1
    assert "Unexpected" not in started.err
    assert cli("archive", "lab-one", "--dest", str(tmp_path)).code == 0
    result = cli("rm", "lab-one", "--data", answers="lab-one\n", terminal=True)
    assert result.code == 0
    assert not lab.exists()


def test_damaged_scope_is_a_problem_like_any_other(cli, lab, damage):
    """The same in the scope does not break anything either.

    Case: `hdock scope` ends with an unexpected error and does not say which file to fix.
    Affects: core.documents.parse, core.scope.check
    How: a value that does not fit its tag; `scope` and `start`.
    """
    damage("scope.yaml", "targets: []", "targets: !!set [1]")
    for command in ("scope", "start"):
        result = cli(command, "lab-one")
        assert result.code == 1
        assert str(lab / "scope.yaml") in result.err
        assert "does not fit its type" in result.err


@pytest.mark.parametrize(
    ("name", "old", "new", "field"),
    [
        ("engagement.yaml", "  tag: hdock:light-2026.12.22", "  tag: " + ESCAPE, "image.tag"),
        ("engagement.yaml", "status: open", "status: open\nclient: " + ESCAPE, "client"),
        ("scope.yaml", "restrictions: []", "restrictions: [" + ESCAPE + "]", "restrictions[0]"),
    ],
)
def test_escapes_in_the_files_do_not_reach_the_terminal(cli, damage, name, old, new, field):
    """A control character is never shown, and prevents starting until it is removed.

    Case: from the container, the title of the window or the clipboard are changed.
    Affects: core.documents.Table, cli.ls, cli.start, cli.scope
    How: an escape in the tag of the image, the client and a restriction.
    """
    damage(name, old, new)
    results = [cli(*args) for args in (["ls"], ["scope", "lab-one"], ["start", "lab-one"])]
    for result in results:
        assert "\x1b" not in result.out + result.err
    assert results[0].code == 0
    assert results[2].code == 1
    assert field + " has control characters" in results[2].err


@pytest.mark.parametrize("text", ["a\x1b[2J", "a\udce9"])
def test_text_hdock_would_not_read_is_not_written(cli, podman, image, workspaces, text):
    """`create` rejects a description that would leave the engagement unusable.

    Case: the engagement is created and never starts, or the error is a Python one.
    Affects: cli.create, core.metadata.parse_text
    How: an escape, and an argument that is not UTF-8.
    """
    result = cli("create", "lab-one", "--modes", "light", "--description", text)
    assert result.code == 2
    assert "control characters" in result.err
    assert not (workspaces / "lab-one").exists()
    assert podman.containers == []


def test_answer_with_control_characters_is_asked_again(cli, image, workspaces, isolated_home):
    """In the questions of an audit, such a text is asked again.

    Case: the arrow keys leave their codes in the name of the client.
    Affects: cli.create, core.metadata.identify_document
    How: codes of the arrows in the client, and a document whose name is not UTF-8.
    """
    document = isolated_home / "signed\udce9.pdf"
    document.write_bytes(b"x")
    answers = ["\x1b[D", "ACME", "", "", str(document), "", "", ""]
    text = "".join(answer + "\n" for answer in answers)
    args = ["create", "acme-web", "--modes", "light", "--type", "audit"]
    result = cli(*args, answers=text, terminal=True)
    assert result.code == 0
    assert result.err.count("which could change the terminal") == 2
    content = (workspaces / "acme-web/engagement.yaml").read_text(encoding="utf-8")
    assert "client: ACME" in content
    assert "document: null" in content


def test_version_is_shown_and_logged(cli, lab, journal_of):
    """`--version` says the version, which every line of the log carries.

    Case: a bug is found, and nobody knows with which version the engagement was made.
    Affects: cli.main, core.journal.record
    How: the option on its own, and the log of a new lab.
    """
    result = cli("--version")
    assert (result.code, result.out) == (0, "hdock {}\n".format(hdock.version()))
    pyproject = paths.Path(__file__).parents[2] / "pyproject.toml"
    assert 'version = "{}"'.format(hdock.version()) in pyproject.read_text(encoding="utf-8")
    assert {entry["version"] for entry in journal_of(lab)} == {hdock.version()}
