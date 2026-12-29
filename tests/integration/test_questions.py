"""The questions of the CLI in a terminal: moving through the answer, and completing it."""

import os
import sys

import pytest
from real_podman import Terminal

SCRIPT = """\
from hdock.cli import console
from hdock.core import typed_paths

found = [console.ask("Client:"), console.ask("Path:", typed_paths.completions)]
found.append(console.ask("Signer:"))
print("GOT", found)
"""


@pytest.fixture
def terminal(isolated_home):
    """The three questions of the script, in a simulated terminal."""
    (isolated_home / "my papers").mkdir()
    (isolated_home / "my papers/signed one.pdf").touch()
    env = {**os.environ, "HOME": str(isolated_home), "TERM": "xterm-256color"}
    opened = Terminal([sys.executable, "-c", SCRIPT], env)
    yield opened
    opened.close()


def test_answers_can_be_edited_and_paths_completed(terminal):
    """The arrows move through the answer, and Tab completes a path with spaces.

    Case: the left arrow writes `^[[D`, and a long path has to be typed whole.
    Affects: cli.line_editor, cli.console.ask
    How: a letter that was missing in the middle, with accents around; a path completed in two
        steps; and Tab in a question that is not about a path, where there is nothing to offer.
    """
    terminal.expect("Client:")
    terminal.send("ñCE\x1b[D\x1b[DA\r")
    terminal.expect("Path:")
    terminal.send("~/my\t")
    terminal.expect("papers/")
    terminal.send("si\t\r")
    terminal.expect("Signer:")
    terminal.send("~/my\t\r")
    assert terminal.wait() == 0
    [answers] = [line for line in terminal.text.splitlines() if line.startswith("GOT")]
    assert answers.startswith("GOT ['ñACE', '~/my papers/signed one.pdf', '~/my")
    assert "papers" not in answers.rpartition("', '")[2]


def test_questions_do_not_mix_with_the_output(cli, image):
    """With the output redirected, the questions still go to stderr.

    Case: `hdock create … > file` waits for an answer to a question that nobody sees.
    Affects: cli.line_editor.is_usable, cli.console.ask
    How: an audit whose input is a terminal and whose outputs are not.
    """
    options = ["--modes", "light", "--type", "audit"]
    result = cli("create", "acme-web", *options, answers="ACME\n", terminal=True)
    assert result.code == 0
    assert "Client: " in result.err
    assert [line.split(":")[0] for line in result.out.splitlines()] == [
        "Engagement",
        "Image",
        "Workspace",
    ]
