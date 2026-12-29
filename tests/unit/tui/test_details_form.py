"""The form with the details of an engagement."""

import threading
from datetime import date

import pytest
from driver import NARROW, WIDE, use
from fake_core import engagement
from textual.widgets import Input

from hdock.core import metadata_form
from hdock.core.errors import HdockError
from hdock.core.inventory import State
from hdock.core.metadata import Authorization, Kind
from hdock.core.metadata_form import Form, FormError, Saved
from hdock.tui.details_screen import DetailsScreen

DETAILS = {
    "client": "ACME [b](made up)[/]",
    "start": date(2027, 1, 11),
    "authorization": Authorization("signed.pdf", "9f" * 32, "A. Person"),
    "source_ips": ("192.0.2.77",),
}


@pytest.fixture
def audit(core):
    """The only engagement is an audit with some of its details."""
    core.statuses = [engagement("acme-web", kind=Kind.AUDIT, **DETAILS)]
    return core


def test_form_starts_with_what_there_is(audit):
    """The form shows each detail, and saving sends to `core` what was typed over them.

    Case: a field is saved in the place of another, or what was not touched is deleted.
    Affects: tui.details_screen.DetailsScreen, tui.preparation
    How: an audit with markup in its client; the last day is typed and Enter saves. The document
        is shown only by its name, because its path is not known.
    """

    async def scenario(terminal):
        await terminal.press("e")
        for text in ("ACME [b](made up)[/]", "2027-01-11", "signed.pdf", "A. Person", "192.0.2.77"):
            assert text in terminal.text
        await terminal.press("down", "down", "down", *"2027-01-15", "enter")
        assert terminal.app.screen is terminal.main
        assert "acme-web: details saved" in terminal.text

    use(scenario)
    form = Form(
        description="Web practice",
        client="ACME [b](made up)[/]",
        start="2027-01-11",
        expected_end="2027-01-15",
        signer="A. Person",
        source_ips="192.0.2.77",
    )
    assert audit.calls == [("save", "acme-web", form)]


def test_lab_only_has_a_description(core):
    """The form of a lab does not ask for what only an audit has.

    Case: a lab ends up with a client and an authorization, and looks like an audit.
    Affects: tui.details_screen.DetailsScreen
    How: the fields of a running lab, and another description.
    """

    async def scenario(terminal):
        await terminal.press("e")
        assert [field.id for field in terminal.app.screen.query(Input)] == ["description"]
        await terminal.press(*" 2", "enter")

    use(scenario)
    assert core.calls == [("save", "lab-demo", Form(description="Web practice 2"))]


def test_mistakes_are_shown_inside(audit):
    """What is wrong is told in the form, which keeps everything and goes to the first mistake.

    Case: a wrong date closes the form, and the other seven fields have to be typed again.
    Affects: tui.details_screen.DetailsScreen.show_problem
    How: two mistakes, one with markup; then they are solved and it is saved.
    """
    audit.save_error = FormError({"start": "[b]x[/] is not a date", "source_ips": "not an IP"})

    async def scenario(terminal):
        await terminal.press("e")
        dialog = terminal.app.screen
        dialog.query_one("#client", Input).value = "Other"
        await terminal.press("enter")
        assert terminal.app.screen is dialog
        assert "First day: [b]x[/] is not a date" in terminal.text
        assert "Your IPs: not an IP" in terminal.text
        assert "saving…" not in terminal.text
        assert terminal.app.focused.id == "start"
        assert [label.parent.query_one(Input).id for label in dialog.query(".-invalid")] == [
            "start",
            "source_ips",
        ]
        audit.save_error = None
        await terminal.press("enter")
        assert terminal.app.screen is terminal.main
        assert audit.calls[-1][2].client == "Other"

    use(scenario)


@pytest.mark.parametrize(
    ("saved", "told", "untold"),
    [
        (Saved(changed=False), "", "details saved"),
        (Saved(True, "[b]part of the logs[/] was missing"), "[b]part of the logs[/]", "xx"),
    ],
)
def test_result_of_saving_is_told(audit, saved, told, untold):
    """If nothing changed it does not say that it was saved, and warnings are shown.

    Case: the logs had been deleted, and nobody finds out.
    Affects: tui.preparation.Preparation._save_details
    How: a form that changes nothing and one that `core` answers with a warning.
    """
    audit.saved = saved

    async def scenario(terminal):
        await terminal.press("e", "enter")
        assert terminal.app.screen is terminal.main
        assert told in terminal.text
        assert untold not in terminal.text

    use(scenario)


def test_form_can_be_cancelled(audit):
    """Esc and Cancel close the form without saving.

    Case: a change of mind ends up in the file.
    Affects: tui.details_screen.DetailsScreen.action_cancel
    How: something typed, and each way of cancelling.
    """

    async def scenario(terminal):
        await terminal.press("e", "x", "escape")
        assert terminal.app.screen is terminal.main
        await terminal.press("e", "x")
        await terminal.pilot.click("#cancel")
        await terminal.settle()
        assert terminal.app.screen is terminal.main

    use(scenario)
    assert audit.calls == []


def test_form_stays_while_saving(audit, monkeypatch):
    """While it is being saved, the form cannot be closed, and it is not saved twice.

    Case: Esc hides that the details could not be saved.
    Affects: tui.details_screen.DetailsScreen
    How: a save that does not end until Enter and Esc have been pressed.
    """
    release = threading.Event()

    def slow(current, form):
        release.wait(10)
        return audit.save_details(current, form)

    monkeypatch.setattr(metadata_form, "save", slow)

    async def scenario(terminal):
        await terminal.press("e")
        await terminal.pilot.press("enter")
        await terminal.pilot.pause()
        assert "Saving…" in terminal.text
        await terminal.pilot.press("enter", "escape")
        assert isinstance(terminal.app.screen, DetailsScreen)
        release.set()
        await terminal.settle()
        assert terminal.app.screen is terminal.main

    try:
        use(scenario)
    finally:
        release.set()
    assert len(audit.calls) == 1


@pytest.mark.parametrize("error", [HdockError("[b]engagement.yaml[/] is damaged"), OSError("odd")])
def test_damaged_details_show_the_reason(audit, error):
    """If the details cannot be read, the form gives way to the reason.

    Case: an empty form is saved over what could not be read.
    Affects: tui.details_screen.DetailsScreen, tui.preparation
    How: a damaged file and an unexpected error.
    """
    audit.details_error = error

    async def scenario(terminal):
        await terminal.press("e")
        assert not isinstance(terminal.app.screen, DetailsScreen)
        assert str(error) in terminal.text
        await terminal.press("escape")
        assert terminal.app.screen is terminal.main

    use(scenario)


def test_path_of_the_document_is_suggested(audit, isolated_home):
    """The right arrow accepts how the path goes on, as many times as needed.

    Case: the whole path of the document has to be typed, or Tab stops changing fields.
    Affects: tui.details_screen._PathSuggester
    How: a document with spaces in two steps, and Tab from there.
    """
    (isolated_home / "my papers").mkdir()
    (isolated_home / "my papers/signed one.pdf").touch()

    async def scenario(terminal):
        await terminal.press("e")
        field = terminal.app.screen.query_one("#document", Input)
        field.focus()
        await terminal.press(*"~/my")
        await terminal.until(lambda: field._suggestion)
        await terminal.press("right")
        assert field.value == "~/my papers/"
        await terminal.until(lambda: field._suggestion)
        await terminal.press("right")
        assert field.value == "~/my papers/signed one.pdf"
        await terminal.press("tab")
        assert terminal.app.focused.id == "signer"

    use(scenario)


@pytest.mark.parametrize("size", [WIDE, NARROW])
def test_whole_form_fits(audit, size):
    """Every field and button is on the screen, with a mistake in each field.

    Case: at 80x24, the button to save is below the end of the screen.
    Affects: tui.details_screen.DetailsScreen, hdock.tcss
    How: an audit, with a long mistake in six fields.
    """
    names = ["start", "expected_end", "document", "client", "source_ips", "source_macs"]
    audit.save_error = FormError(dict.fromkeys(names, "is wrong " * 12))

    async def scenario(terminal):
        await terminal.press("e", "enter")
        screen = terminal.app.screen
        assert "is wrong" in terminal.text
        for widget in screen.query("Input, Button"):
            assert screen.region.contains_region(widget.region), widget.id
            assert screen.get_widget_at(*widget.region.offset)[0] is widget
        for label in ("Description", "Expected last day", "Your MACs", "Save", "Cancel"):
            assert label in terminal.text

    use(scenario, size)


@pytest.mark.parametrize("cancelled", [True, False])
def test_new_audit_goes_on_with_its_details(core, cancelled):
    """After creating an audit its form opens, and closing it leaves the audit selected.

    Case: cancelling the form deletes the audit, or the selection goes back to another one.
    Affects: tui.new_dialogs.NewScreen, tui.flows.Flows.created, tui.main_screen
    How: the type chosen with the keyboard; then the form is cancelled or saved.
    """

    async def scenario(terminal):
        await terminal.press(
            "n", *"new-audit", "tab", "tab", "down", "enter", "tab", "tab", "enter"
        )
        dialog = terminal.app.screen
        assert isinstance(dialog, DetailsScreen)
        assert "Details of new-audit" in terminal.text
        assert terminal.app.focused.id == "description"
        dialog.query_one("#client", Input).value = "ACME"
        if cancelled:
            await terminal.press("escape")
        else:
            await terminal.press("enter")
        assert terminal.app.screen is terminal.main
        assert terminal.selected == "new-audit"

    use(scenario, NARROW)
    assert core.calls[0] == ("create", "new-audit", "audit", "hdock:new", "")
    assert len(core.calls) == 1 + (not cancelled)
    [created] = [status for status in core.statuses if status.id == "new-audit"]
    assert (created.engagement.kind, created.state) == (Kind.AUDIT, State.STOPPED)
