"""Preparing and starting an audit in the TUI, on top of the real `core`."""

from contextlib import contextmanager

import pytest
import yaml
from driver import NARROW, use
from textual.widgets import Input

from hdock.core.inventory import State
from hdock.tui.app import HdockApp
from hdock.tui.dialogs import ErrorScreen
from hdock.tui.scope_screens import ScopeScreen

SCOPE = """\
schema_version: 1
targets:
  - {type: cidr, value: 192.0.2.0/24}
window:
  days: [mon, tue, wed, thu, fri]
  hours: 09:00-14:00
  timezone: Europe/Madrid
"""


@pytest.fixture(autouse=True)
def lent_terminal(monkeypatch):
    """Without a terminal, Textual cannot lend it."""

    @contextmanager
    def suspended():
        try:
            yield
        except BaseException as error:
            # The real one would not take the terminal back.
            pytest.fail("The TUI is left suspended: {!r}".format(error))

    monkeypatch.setattr(HdockApp, "suspend", lambda self: suspended())


@pytest.fixture
def audit(cli, image, workspaces):
    """`acme-web`, an audit without its details. Returns its workspace."""
    assert cli("create", "acme-web", "--modes", "light", "--type", "audit").code == 0
    return workspaces / "acme-web"


async def edit_scope(terminal, expected):
    """From its screen, presses `e` and waits for what the dialog after the editor says."""
    await terminal.pilot.press("e")
    await terminal.shows(expected)


def test_audit_is_prepared_and_started(podman, image, workspaces, document, editor, journal_of):
    """An audit is created, completed and started without leaving the TUI, except for the editor.

    Case: something can only be done with a command, or the detail still says that it is not
        ready after completing it.
    Affects: tui.preparation, core.metadata_form, core.scope_draft, core.engagements.start
    How: the whole way with the keyboard; the document as a dragged file would leave it. It is
        tried once halfway, which leads to the scope.
    """
    editor.texts = [SCOPE]

    async def scenario(terminal):
        await terminal.press("n", *"acme-web", "tab", "tab", "down", "enter", "tab", "tab")
        await terminal.press("enter")
        form = terminal.app.screen
        values = {
            "client": "ACME (made up)",
            "start": "2026-12-22",
            "expected_end": "2026-12-23",
            "document": "'{}'".format(document),
            "signer": "A. Person",
            "emergency_contact": "555 0100",
        }
        for name, value in values.items():
            form.query_one("#" + name, Input).value = value
        await terminal.press("enter")
        assert terminal.app.screen is terminal.main
        assert "Not ready: 4 things missing" in terminal.text
        await terminal.press("s")
        assert "targets" in terminal.text
        await terminal.press("enter")
        assert isinstance(terminal.app.screen, ScopeScreen)
        await edit_scope(terminal, "Save the scope of acme-web")
        await terminal.press("enter")
        assert "192.0.2.0/24" in terminal.text
        await terminal.press("escape")
        assert "Not ready" not in terminal.text
        await terminal.press("s")
        assert "acme-web: running" in terminal.text

    use(scenario, NARROW)
    assert podman.container("acme-web")["State"] == "running"
    entries = journal_of(workspaces / "acme-web")
    assert [(entry["action"], entry["result"]) for entry in entries] == [
        ("create", "ok"),
        ("scope", "ok"),
        ("edit", "ok"),
        ("scope", "ok"),
        ("start", "ok"),
    ]
    assert entries[2]["detail"]["changes"]["client"] == {"before": None, "after": "ACME (made up)"}
    content = yaml.safe_load((workspaces / "acme-web/engagement.yaml").read_text(encoding="utf-8"))
    assert content["authorization"]["document"] == "signed papers.pdf"


def test_change_by_hand_is_recorded_on_starting(cli, podman, lab, journal_of):
    """After changing the scope by hand, `s` asks for the reason, records it and starts.

    Case: the reason that was typed is lost, or the scope stays without a record.
    Affects: tui.preparation.Preparation._ask_reason, core.readiness.record_scope
    How: a lab that had been started; first the dialog is cancelled, which changes nothing.
    """
    assert cli("start", "lab-one").code == 0
    assert cli("stop", "lab-one").code == 0
    file = lab / "scope.yaml"
    file.write_text(file.read_text(encoding="utf-8") + "# By hand\n", encoding="utf-8")

    async def scenario(terminal):
        await terminal.press("s")
        assert "+# By hand" in terminal.text
        await terminal.press("escape")
        assert podman.container("lab-one")["State"] == "exited"
        assert [entry["action"] for entry in journal_of(lab)].count("scope") == 1
        await terminal.press("s")
        await terminal.press(*"By mail", "enter")
        assert "lab-one: running" in terminal.text

    use(scenario)
    [_, recorded] = [entry for entry in journal_of(lab) if entry["action"] == "scope"]
    assert recorded["detail"]["reason"] == "By mail"
    assert journal_of(lab)[-1]["action"] == "start"


def test_wrong_scope_is_not_lost(lab, editor):
    """With a mistake, the editor opens again with what had been typed, and the file is the same.

    Case: a missing quote loses half an hour of typing.
    Affects: tui.preparation.Preparation._edit_until_valid, core.scope_draft
    How: a mistake, back to the editor and closing the TUI there; `editor` checks that nothing is
        left in the private directory.
    """
    wrong = SCOPE.replace("192.0.2.0/24", "192.0.2.0/240")
    editor.texts = [wrong, None]
    file = lab / "scope.yaml"
    before = file.read_bytes()

    async def scenario(terminal):
        await terminal.press("p")
        await edit_scope(terminal, "192.0.2.0/240")
        await terminal.pilot.press("enter")
        await terminal.until(lambda: len(editor.seen) == 2)
        await terminal.shows("Back to the editor")
        await terminal.pilot.press("ctrl+q")

    assert use(scenario).return_code == 0
    assert editor.seen[1] == wrong
    assert file.read_bytes() == before


def test_missing_editor_is_told(monkeypatch, lab, editor):
    """Without an editor, the dialog says how to define it, and the TUI goes on.

    Case: the TUI closes, or shows a Python error.
    Affects: tui.preparation.Preparation._edit_scope, core.host.open_editor
    How: neither VISUAL nor EDITOR.
    """
    monkeypatch.delenv("EDITOR")

    async def scenario(terminal):
        await terminal.press("p")
        await edit_scope(terminal, "There is no editor to open")
        await terminal.press("escape", "escape")
        assert terminal.app.screen is terminal.main

    use(scenario)


def test_damaged_details_say_how_to_fix_them(audit):
    """With a damaged `engagement.yaml`, the TUI gives the command that opens it as text.

    Case: the form opens empty, and saving it deletes what could not be read.
    Affects: tui.details_screen, core.metadata_changes.Current.engagement
    How: a client that is a number; the detail also counts it.
    """
    file = audit / "engagement.yaml"
    text = file.read_text(encoding="utf-8").replace("client: null", "client: 7")
    file.write_text(text, encoding="utf-8")

    async def scenario(terminal):
        assert "to fix" in terminal.text
        await terminal.press("e")
        assert isinstance(terminal.app.screen, ErrorScreen)
        assert "client must be text" in terminal.text
        assert "hdock edit acme-web" in terminal.text

    use(scenario)
    assert file.read_text(encoding="utf-8") == text


@pytest.mark.parametrize("odd", ["[red]odd[/]", "\\e[31modd"])
def test_files_of_the_container_are_only_text(cli, audit, odd):
    """Escape sequences and markup in the two files never reach the terminal as such.

    Case: a program in the container writes a client or a target that changes the screen.
    Affects: tui.detail, tui.details_screen, tui.scope_screens
    How: each of them in the client and in a note of the scope, and both in a comment, in every
        place that shows them.
    """
    file = audit / "engagement.yaml"
    text = file.read_text(encoding="utf-8")
    file.write_text(text.replace("client: null", 'client: "{}"'.format(odd)), encoding="utf-8")
    note = '  - {{type: ip, value: 192.0.2.1, note: "{}"}}\n'.format(odd)
    (audit / "scope.yaml").write_text(
        "schema_version: 1\ntargets:\n" + note + "# \x1b[31m [red]raw[/]\n", encoding="utf-8"
    )
    # So that the scope is shown whole, comments included.
    (audit / "logs/management.log").unlink()
    texts = []

    async def scenario(terminal):
        texts.append(terminal.text)
        for key in ("e", "p", "s"):
            await terminal.press(key)
            assert terminal.app.screen is not terminal.main
            texts.append(terminal.text)
            await terminal.press("escape")

    use(scenario)
    assert "[red]raw[/]" in "".join(texts)
    assert not any("\x1b" in text for text in texts)


def test_type_is_listed(cli, podman, audit, lab):
    """The list of the TUI and `ls` have the type of each engagement, with one call to Podman.

    Case: `ls` takes longer with each engagement, or an audit is taken for a lab.
    Affects: cli.ls, tui.tables.EngagementsPanel
    How: an audit, a lab and a container whose directory is missing.
    """
    lab.rename(lab.with_name("lab-two"))
    podman.calls.clear()
    rows = [line.split() for line in cli("ls").out.splitlines()[1:]]
    assert podman.commands() == ["ps"]
    found = {row[0]: row[1] for row in rows}
    assert found["acme-web"] == "audit"
    assert found["lab-one"] == "-"

    async def scenario(terminal):
        for line in terminal.text.splitlines():
            cells = line.replace("│", " ").split()
            if cells and cells[0] in found:
                assert cells[1] == found[cells[0]]
        assert terminal.main.find("lab-one").status.state == State.NO_WORKSPACE

    use(scenario)
