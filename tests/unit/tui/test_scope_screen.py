"""Seeing the scope of an engagement, and editing it without leaving the TUI."""

import signal

import pytest
from driver import NARROW, WIDE, use
from fake_core import checked
from textual.widgets import Input

from hdock.core.errors import HdockError
from hdock.core.scope import Scope, Target, TargetType, Window
from hdock.core.scope_versions import Change
from hdock.tui.dialogs import ErrorScreen, MessageScreen
from hdock.tui.scope_screens import ScopeChangeScreen, ScopeScreen

BEFORE = b"targets:\n- 192.0.2.0/24\n"
NOW = b"targets:\n- 192.0.2.0/24\n- '[b]odd[/]'\n"
MISTAKE = ("targets[0]", "[b]has no type[/]")


def change(needs_reason=True, before=BEFORE, previous="1" * 64):
    return Change(previous, "2" * 64, before, NOW, needs_reason)


async def edit(terminal, expected):
    """Presses `e` and waits for what the TUI says after the editor."""
    await terminal.pilot.press("e")
    await terminal.shows(expected)


@pytest.mark.parametrize("size", [WIDE, NARROW])
def test_scope_is_shown(core, size):
    """The screen shows what may be tested, as text, and says nothing about what is right.

    Case: a note with markup breaks the screen or hides a target.
    Affects: tui.scope_screens.ScopeScreen
    How: a scope with markup in a note, valid and recorded.
    """
    target = Target(TargetType.CIDR, "192.0.2.0/24", note="[b]office[/]")
    core.scope = checked(
        scope=Scope((target,), (), Window((), "22:00-06:00", None), ("No [red]DoS",))
    )

    async def scenario(terminal):
        await terminal.press("p")
        for text in ("Scope of lab-demo", "192.0.2.0/24", "[b]office[/]", "No [red]DoS"):
            assert text in terminal.text
        for text in ("not recorded", "not valid", "will not start", "Warning"):
            assert text not in terminal.text
        await terminal.press("escape")
        assert terminal.app.screen is terminal.main

    use(scenario, size)


@pytest.mark.parametrize(
    ("scope", "expected", "unexpected"),
    [
        (checked(("window.days", "is required")), "will not start until this is complete", "valid"),
        (checked(MISTAKE, scope=None), "The scope is not valid", "Targets:"),
        (checked(warnings=[("targets", "[b]very wide[/]")]), "Warning: ", "will not start"),
    ],
)
def test_problems_of_the_scope_are_shown(core, scope, expected, unexpected):
    """What is missing, what is wrong and what is only odd are told apart.

    Case: an audit that lacks its window looks ready, or a warning looks like a mistake.
    Affects: tui.scope_screens.ScopeScreen
    How: a scope with each of them, with markup.
    """
    core.scope = scope

    async def scenario(terminal):
        await terminal.press("p")
        assert expected in terminal.text
        assert unexpected not in terminal.text
        for problem in (*scope.report.problems, *scope.report.warnings):
            assert str(problem) in terminal.text

    use(scenario)


@pytest.mark.parametrize(
    ("found", "expected", "unexpected"),
    [
        (change(), ["ask you why", "+- '[b]odd[/]'"], "There is no copy"),
        (change(before=None), ["ask you why", "There is no copy", "- '[b]odd[/]'"], "+- "),
        (change(before=None, previous=None), ["No version of the scope is recorded"], "+- "),
        (change(needs_reason=False), ["It will be when the engagement starts"], "odd"),
    ],
)
def test_unrecorded_change_is_shown(core, found, expected, unexpected):
    """A scope changed by hand shows its differences, before being asked about it.

    Case: starting asks for the reason of a change that the user cannot see.
    Affects: tui.scope_screens.ScopeScreen, text.change_heading
    How: a change with a copy of the previous version, without it, without any version, and one
        that needs no reason, because it was never started.
    """
    core.scope_change = found

    async def scenario(terminal):
        await terminal.press("p")
        for text in expected:
            assert text in terminal.text
        assert unexpected not in terminal.text

    use(scenario)


def test_edited_scope_is_saved_with_its_reason(core):
    """After the editor, the differences and the reason are asked in one dialog.

    Case: the reason of a change ends up empty, or the scope changes without confirming it.
    Affects: tui.preparation.Preparation._edit_scope, tui.scope_screens.ScopeChangeScreen
    How: an edition that needs a reason; Enter does nothing until there is one. The screen then
        shows the new scope.
    """
    core.edited = [checked(("window.days", "is required"), content=NOW)]
    core.scope_change = change()

    async def scenario(terminal):
        await terminal.press("p")
        await edit(terminal, "Save the scope of")
        assert isinstance(terminal.app.screen, ScopeChangeScreen)
        assert "+- '[b]odd[/]'" in terminal.text
        assert "window.days is required" in terminal.text
        assert terminal.app.screen.query_one("#accept").disabled
        await terminal.pilot.press("space", "enter")
        assert isinstance(terminal.app.screen, ScopeChangeScreen)
        await terminal.press(*"By mail", "enter")
        assert isinstance(terminal.app.screen, ScopeScreen)
        assert "lab-demo: scope saved" in terminal.text
        assert "window.days is required" in terminal.text

    use(scenario)
    assert core.calls == [("edit", "lab-demo"), ("save scope", "lab-demo", NOW, "By mail")]
    assert core.drafts == 0


def test_reason_is_only_asked_if_needed(core):
    """Before the first start, the scope is saved without a reason.

    Case: preparing an audit asks for a reason on every change.
    Affects: tui.scope_screens.ScopeChangeScreen
    How: a change that does not need one, accepted with Enter.
    """
    core.edited = [checked(content=NOW)]
    core.scope_change = change(needs_reason=False)

    async def scenario(terminal):
        await terminal.press("p")
        await edit(terminal, "Save the scope of")
        assert not terminal.app.screen.query(Input)
        await terminal.press("enter")

    use(scenario)
    assert core.calls[-1] == ("save scope", "lab-demo", NOW, None)


def test_edited_scope_can_be_discarded(core):
    """Without accepting it nothing is saved, and an edition without changes asks nothing.

    Case: Esc saves the scope, or leaves the copy behind.
    Affects: tui.preparation.Preparation._edit_and_save
    How: Esc after a change, and then an editor that touches nothing.
    """
    core.edited = [checked(content=NOW)]
    core.scope_change = change()

    async def scenario(terminal):
        await terminal.press("p")
        await edit(terminal, "Save the scope of")
        await terminal.press("escape")
        assert "nothing was saved" in terminal.text
        core.scope_change = None
        await edit(terminal, "the scope has not changed")
        await terminal.settle()
        assert isinstance(terminal.app.screen, ScopeScreen)

    use(scenario)
    assert core.calls == [("edit", "lab-demo")] * 2
    assert core.drafts == 0


@pytest.mark.parametrize("back", [True, False])
def test_wrong_scope_goes_back_to_the_editor(core, back):
    """A scope with mistakes is not saved: it can be edited again or discarded.

    Case: a typo loses everything that was typed, or an invalid scope is saved.
    Affects: tui.preparation.Preparation._edit_until_valid
    How: a mistake with markup in the first edition; Enter goes back and Esc discards it.
    """
    core.edited = [checked(MISTAKE, scope=None, content=b"x"), checked(content=NOW)]
    core.scope_change = change(needs_reason=False)

    async def scenario(terminal):
        await terminal.press("p")
        await edit(terminal, "Back to the editor")
        assert isinstance(terminal.app.screen, MessageScreen)
        assert "[b]has no type[/]" in terminal.text
        if back:
            await terminal.pilot.press("enter")
            await terminal.until(lambda: isinstance(terminal.app.screen, ScopeChangeScreen))
            await terminal.press("enter")
        else:
            await terminal.press("escape")
        assert isinstance(terminal.app.screen, ScopeScreen)

    use(scenario)
    names = ["edit"]
    if back:
        names = ["edit", "edit", "save scope"]
    assert [call[0] for call in core.calls] == names
    assert core.drafts == 0


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (HdockError("Define it with:\n  export EDITOR=vim"), "export EDITOR=vim"),
        (RuntimeError("odd"), "Unexpected error: RuntimeError('odd')"),
        (None, "interrupted with Ctrl+C"),
    ],
)
def test_failed_editor_does_not_close_the_tui(core, failure, expected):
    """Whatever happens to the editor, the TUI comes back and says it.

    Case: without an editor, or with Ctrl+C in it, the whole TUI closes.
    Affects: tui.terminal.edit, tui.preparation.Preparation._edit_scope
    How: an editor that raises each error; the last one is a real SIGINT. Then it works.
    """

    def fail():
        if failure is None:
            signal.raise_signal(signal.SIGINT)
        raise failure

    core.editor = fail

    async def scenario(terminal):
        handler = signal.getsignal(signal.SIGINT)
        await terminal.press("p")
        await edit(terminal, expected)
        assert isinstance(terminal.app.screen, ErrorScreen)
        assert signal.getsignal(signal.SIGINT) is handler
        assert core.drafts == 0
        await terminal.press("escape")
        core.editor = lambda: None
        await edit(terminal, "the scope has not changed")
        await terminal.settle()
        assert isinstance(terminal.app.screen, ScopeScreen)

    use(scenario)


def test_scope_that_is_not_saved_says_why(core):
    """If the scope cannot be saved, the reason is shown and the screen stays.

    Case: the file changed from another terminal, and the TUI says that it was saved.
    Affects: tui.preparation.Preparation._edit_scope
    How: a save that fails.
    """
    core.edited = [checked(content=NOW)]
    core.scope_change = change(needs_reason=False)
    core.save_error = HdockError("It was changed meanwhile")

    async def scenario(terminal):
        await terminal.press("p")
        await edit(terminal, "Save the scope of")
        await terminal.pilot.press("enter")
        await terminal.shows("It was changed meanwhile")
        assert "scope saved" not in terminal.text
        await terminal.press("escape")
        assert isinstance(terminal.app.screen, ScopeScreen)

    use(scenario)


def test_scope_that_cannot_be_read_shows_the_reason(core):
    """If there is no scope to show, the screen gives way to the reason.

    Case: an empty screen looks like an empty scope.
    Affects: tui.scope_screens.ScopeScreen, tui.preparation
    How: a read that fails, after the main screen has been filled.
    """

    async def scenario(terminal):
        core.error = HdockError("[b]acme[/] has no workspace")
        await terminal.press("p")
        assert isinstance(terminal.app.screen, ErrorScreen)
        assert "[b]acme[/] has no workspace" in terminal.text

    use(scenario)


@pytest.mark.parametrize("keys", [["ctrl+q"], ["escape", "escape", "q", "q"]])
def test_quitting_leaves_no_copy(core, keys):
    """On quitting with the changes still to be accepted, the private copy is deleted.

    Case: the scope of a client stays in memory until the machine is turned off.
    Affects: tui.preparation.Preparation._edit_scope
    How: Ctrl+Q with the dialog open, and going back step by step.
    """
    core.edited = [checked(content=NOW)]
    core.scope_change = change()

    async def scenario(terminal):
        await terminal.press("p")
        await edit(terminal, "Save the scope of")
        assert core.drafts == 1
        await terminal.pilot.press(*keys)

    assert use(scenario).return_code == 0
    assert core.drafts == 0
    assert core.calls == [("edit", "lab-demo")]


@pytest.mark.parametrize("size", [WIDE, NARROW])
def test_long_change_can_be_read_and_accepted(core, size):
    """With a long change, everything can be reached: the last line, the reason and the buttons.

    Case: a scope of a hundred targets pushes the buttons off the screen.
    Affects: tui.scope_screens, hdock.tcss
    How: a hundred new targets and several things missing. The arrows scroll the differences
        even with the focus on the reason.
    """
    lines = b"".join(b"- 192.0.2.%d\n" % number for number in range(100))
    core.scope_change = Change("1" * 64, "2" * 64, BEFORE, BEFORE + lines, needs_reason=True)
    core.edited = [checked(("window.days", "is required"), content=NOW)]

    async def scenario(terminal):
        await terminal.press("p")
        await terminal.press(*["pagedown"] * 15)
        assert "+- 192.0.2.99" in terminal.text
        await edit(terminal, "Save the scope of")
        for text in ("Reason", "Save", "Discard", "192.0.2.0"):
            assert text in terminal.text
        await terminal.pilot.press(*["pagedown"] * 15)
        assert "+- 192.0.2.99" in terminal.text
        assert "window.days is required" in terminal.text
        assert terminal.app.focused.id == "reason"

    use(scenario, size)
