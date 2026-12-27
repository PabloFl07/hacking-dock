"""The YAML of a workspace, which the container can write as it likes."""

import os

import pytest

from hdock.core import documents, safe_text
from hdock.core.errors import HdockError


@pytest.fixture
def file(tmp_path):
    return tmp_path / "data.yaml"


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (b"excluded: [a]\nexcluded: []\n", "'excluded' is repeated"),
        (b"window:\n  hours: a\n  'hours': b\n", "'hours' is repeated"),
        (b"a: &x [1]\nb: *x\n", "aliases are not accepted"),
        (b"a: [", "not valid YAML"),
        (b"a: 2026-13-40", "not valid YAML"),
        (b"a: \xff", "not valid YAML"),
        (b"a: " + b"[" * 100_000, "not valid YAML"),
        (b"a: !!python/object/apply:os.getcwd []", "not valid YAML"),
        (b"a: !!bool potato", "does not fit its type"),
        (b"a: !!int ''", "does not fit its type"),
        (b"a: !!float ''", "does not fit its type"),
        (b"a: !!timestamp ''", "does not fit its type"),
        (b"a: !!set [1]", "does not fit its type"),
        (b"", "has no fields"),
        (b"- a", "has no fields"),
        (b"#" * 1_000_001, "too large"),
    ],
)
def test_unusable_file_says_why(file, content, reason):
    """A file that cannot be trusted is rejected with its reason, and nothing breaks.

    Case: of two `excluded`, the first one is lost without warning; or a file written by a
        program in the container hangs `hdock ls` or runs code on the host.
    Affects: core.documents.read
    How: repeated keys, an alias, broken YAML, another encoding, an impossible date, thousands
        of nested lists, a Python object, values that do not fit their tag, no fields and more
        than 1 MB.
    """
    file.write_bytes(content)
    with pytest.raises(HdockError, match=reason):
        documents.read(file)


@pytest.mark.parametrize("kind", ["link", "pipe", "directory", "missing"])
def test_only_regular_files_are_read(file, tmp_path, kind):
    """Links, pipes and directories are not read.

    Case: the container replaces the file with a link to one of the user's, or with a pipe that
        leaves hdock waiting forever.
    Affects: core.documents.read
    How: a link to a valid file, a pipe without a writer, a directory and nothing.
    """
    if kind == "link":
        target = tmp_path / "other.yaml"
        target.write_text("a: 1\n", encoding="utf-8")
        file.symlink_to(target)
    elif kind == "pipe":
        os.mkfifo(file)
    elif kind == "directory":
        file.mkdir()
    with pytest.raises(HdockError):
        documents.read(file)


def test_failed_write_keeps_the_previous_file(file, monkeypatch):
    """If the file cannot be replaced, the previous one stays whole and nothing is left over.

    Case: the disk fills up and engagement.yaml is left empty or cut.
    Affects: core.documents.write
    How: the rename fails when the new contents are already written.
    """
    file.write_text("a: 1\n", encoding="utf-8")

    def fail(*args):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(type(file), "replace", fail)
    with pytest.raises(HdockError, match="No space left"):
        documents.write(file, {"a": 2})
    assert file.read_text(encoding="utf-8") == "a: 1\n"
    assert list(file.parent.iterdir()) == [file]


@pytest.mark.parametrize(
    ("text", "accepted"),
    [
        ("Café 👩‍💻\n\tsecond line", True),
        ("a\x1b[2J", False),
        ("a\x07", False),
        ("a\x9b2J", False),
        ("a\r", False),
        ("a\x00", False),
        ("a\ud800", False),
    ],
)
def test_text_that_would_change_the_terminal_is_a_problem(file, text, accepted):
    """A text with control characters is not accepted, alone or in a list.

    Case: `hdock ls` writes to the clipboard, or fails, because of what is in a description.
    Affects: core.documents.Table.text, core.documents.Table.texts
    How: letters, an emoji of several pieces, a line break and a tab; then an escape, a bell,
        the escape of a single character, a carriage return, a null and half a character.
    """
    report = documents.Report("data.yaml")
    table = documents.Table({"one": text, "many": ["fine", text]}, "", report)
    found = (table.text("one"), table.texts("many"))
    if accepted:
        assert found == (text, ("fine", text))
        assert report.problems == []
    else:
        assert found == (None, ("fine",))
        assert [problem.field for problem in report.problems] == ["one", "many[1]"]
        assert all("control characters" in problem.text for problem in report.problems)


def test_messages_do_not_carry_control_characters(file):
    """What a message shows of the file cannot change the terminal.

    Case: a key with an escape sequence clears the screen or hides the message.
    Affects: core.documents.Table.unknown, core.safe_text.shown
    How: an unknown key with an escape, and a very long value.
    """
    file.write_text('"\\e[2Jx": 1\n', encoding="utf-8")
    table = documents.Table(documents.read(file), "", documents.Report("data.yaml"))
    [name] = table.unknown(())
    assert "\x1b" not in name
    assert len(safe_text.shown("a" * 5000)) < 100
