"""Paths typed by the user, or left by dragging a file to the terminal."""

from pathlib import Path

import pytest

from hdock.core import typed_paths


@pytest.fixture
def papers(isolated_home, monkeypatch):
    """A directory with some files, which is the current one."""
    directory = isolated_home / "my papers"
    (directory / "old ones").mkdir(parents=True)
    for name in ("signed one.pdf", "signed two.pdf", "it's.pdf", ".hidden", "new\nline.pdf"):
        (directory / name).touch()
    monkeypatch.chdir(directory)
    return directory


@pytest.mark.parametrize(
    "text",
    [
        "{}/signed one.pdf",
        "'{}/signed one.pdf'",
        '"{}/signed one.pdf"',
        "{}\\ papers/signed\\ one.pdf",
        "~/my papers/signed one.pdf",
        "~/my\\ papers/signed\\ one.pdf",
        "signed one.pdf",
    ],
)
def test_path_is_understood_as_in_a_shell(papers, text):
    """A path can be typed as it is, in quotes or with its spaces escaped.

    Case: a file is dragged to the terminal, and hdock says that it does not exist.
    Affects: core.typed_paths.parse
    How: the ways in which several terminals write the same path.
    """
    if "\\ papers" in text:
        papers_start = str(papers).removesuffix(" papers")
    else:
        papers_start = str(papers)
    found = typed_paths.parse(text.format(papers_start))
    assert found.expanduser().resolve() == papers / "signed one.pdf"


@pytest.mark.parametrize("name", ["'signed one.pdf'", "a\\ b.pdf", "it's.pdf"])
def test_existing_name_goes_before_the_quotes(papers, name):
    """If a file is really called like that, quotes included, that one is meant.

    Case: a file with a quote in its name cannot be chosen in any way.
    Affects: core.typed_paths.parse
    How: files whose names look like a path in quotes, escaped or left halfway.
    """
    (papers / name).touch()
    assert typed_paths.parse(name) == Path(name)


@pytest.mark.parametrize(
    "text", ["'signed", "missing one.pdf", "''", "x" * 5000, "a\0b", "~nobody-here/x"]
)
def test_text_that_is_not_a_path_does_not_fail(papers, text):
    """Whatever is typed, there is a path for the message that says it does not exist.

    Case: a quote without its pair, or a whole paragraph pasted by mistake, closes the TUI.
    Affects: core.typed_paths.parse, core.typed_paths.completions
    How: texts that the shell, the system or Python reject.
    """
    assert typed_paths.parse(text) == Path(text)
    assert typed_paths.completions(text) == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("{}/si", ["{}/signed one.pdf", "{}/signed two.pdf"]),
        ("~/my papers/o", ["~/my papers/old ones/"]),
        ("~/my p", ["~/my papers/"]),
        ("ol", ["old ones/"]),
        ("", ["it's.pdf", "old ones/", "signed one.pdf", "signed two.pdf"]),
        (".h", [".hidden"]),
        ("missing/", []),
    ],
)
def test_path_is_completed_one_level(papers, text, expected):
    """A path is completed keeping what was typed, with the hidden files only if asked for.

    Case: Tab changes `~` or adds quotes that later are taken as part of the name.
    Affects: core.typed_paths.completions
    How: absolute paths, with `~` and relative ones; one name has a line break, which would
        break the line, and is never offered.
    """
    found = typed_paths.completions(text.format(papers))
    assert found == [value.format(papers) for value in expected]
