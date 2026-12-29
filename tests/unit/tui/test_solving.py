"""What prevents starting an engagement, and solving it without leaving the TUI."""

import re
from dataclasses import replace

import pytest
from driver import NARROW, WIDE, use
from fake_core import engagement, missing
from textual.widgets import Button

from hdock.core import readiness
from hdock.core.errors import HdockError
from hdock.core.inventory import State
from hdock.core.metadata import Kind
from hdock.core.readiness import NotReadyError, UnrecordedScopeError
from hdock.core.scope_versions import Change
from hdock.tui.details_screen import DetailsScreen
from hdock.tui.dialogs import ErrorScreen
from hdock.tui.scope_screens import ScopeChangeScreen, ScopeScreen

DETAILS = ("engagement.yaml", "client")
SCOPE = ("scope.yaml", "targets")
CHANGE = Change("1" * 64, "2" * 64, b"targets: []\n", b"targets: ['[b]x[/]']\n", needs_reason=True)


@pytest.fixture
def audit(core):
    """`acme-web`, a stopped audit, is the only engagement."""
    core.statuses = [engagement("acme-web", kind=Kind.AUDIT)]
    return core


def refuse(core, error):
    """Makes both ways of starting it fail."""

    def fail():
        raise error

    core.action_error = error
    core.shell = fail


@pytest.mark.parametrize(("key", "action"), [("s", "start"), ("enter", "shell")])
def test_reason_is_asked_and_it_goes_on(audit, monkeypatch, key, action):
    """With the scope changed by hand, the reason is asked and what was requested is done.

    Case: after giving the reason nothing starts, or a shell opens that nobody asked for.
    Affects: tui.preparation.Preparation.solve, tui.flows
    How: starting and opening a shell; Enter with an empty reason does nothing. Recording it is
        what lets it start. The version is the one that was shown.
    """
    refuse(audit, UnrecordedScopeError("acme-web", CHANGE))
    record = audit.record_scope

    def solve(*values, **options):
        audit.action_error = None
        audit.shell = lambda: True
        return record(*values, **options)

    async def scenario(terminal):
        await terminal.press(key)
        assert isinstance(terminal.app.screen, ScopeChangeScreen)
        assert "+targets: ['[b]x[/]']" in terminal.text
        await terminal.press("enter")
        assert isinstance(terminal.app.screen, ScopeChangeScreen)
        await terminal.press(*"By mail", "enter")
        assert terminal.app.screen is terminal.main
        assert re.search(r"acme-web +audit +running", terminal.text)

    monkeypatch.setattr(readiness, "record_scope", solve)
    use(scenario)
    assert [call[0] for call in audit.calls] == [action, "record", action]
    assert audit.calls[1] == ("record", "acme-web", "By mail", CHANGE.sha256)


@pytest.mark.parametrize("key", ["s", "enter"])
def test_reason_can_be_refused(audit, key):
    """Cancelling records nothing and starts nothing.

    Case: Esc records the change without a reason.
    Affects: tui.preparation.Preparation._ask_reason
    How: Esc with a reason already typed.
    """
    refuse(audit, UnrecordedScopeError("acme-web", CHANGE))

    async def scenario(terminal):
        await terminal.press(key)
        await terminal.press(*"By mail", "escape")
        assert terminal.app.screen is terminal.main
        assert re.search(r"acme-web +audit +stopped", terminal.text)

    use(scenario)
    assert len(audit.calls) == 1


def test_reason_that_is_not_recorded_starts_nothing(audit):
    """If the change cannot be recorded, the reason is shown and nothing starts.

    Case: the scope changes again while the reason is typed, and that version is accepted.
    Affects: tui.preparation.Preparation._ask_reason
    How: recording fails.
    """
    refuse(audit, UnrecordedScopeError("acme-web", CHANGE))
    audit.save_error = HdockError("scope.yaml has changed again")

    async def scenario(terminal):
        await terminal.press("s", *"By mail", "enter")
        assert isinstance(terminal.app.screen, ErrorScreen)
        assert "has changed again" in terminal.text
        await terminal.press("escape")
        assert "recording…" not in terminal.text

    use(scenario)
    assert [call[0] for call in audit.calls] == ["start", "record"]


@pytest.mark.parametrize("key", ["s", "enter"])
@pytest.mark.parametrize(
    ("problems", "keys", "screen"),
    [
        ([DETAILS, SCOPE], ["enter"], DetailsScreen),
        ([DETAILS, SCOPE], ["right", "enter"], ScopeScreen),
        ([DETAILS], ["enter"], DetailsScreen),
        ([SCOPE], ["enter"], ScopeScreen),
        ([DETAILS, SCOPE], ["escape"], None),
    ],
)
def test_what_is_missing_can_be_completed(audit, key, problems, keys, screen):
    """Everything that is missing is listed, with a way to go where each thing is written.

    Case: the user is sent to the scope, which is complete, and the client is still missing.
    Affects: tui.preparation.Preparation._show_problems, tui.dialogs.MessageScreen
    How: something missing in one file or in both, and each button with the keyboard. Nothing
        starts on its own afterwards.
    """
    audit.problems = missing(*problems)
    refuse(audit, NotReadyError("acme-web", audit.validate("acme-web")))

    async def scenario(terminal):
        await terminal.press(key)
        text = " ".join(terminal.text.replace("│", " ").split())
        for file, field in problems:
            assert "{} is required in an audit".format(field) in text
            assert file in text
        offered = {button.id for button in terminal.app.screen.query(Button)}
        assert ("details" in offered) == (DETAILS in problems)
        assert ("scope" in offered) == (SCOPE in problems)
        await terminal.press(*keys)
        if screen is None:
            assert terminal.app.screen is terminal.main
            return
        assert isinstance(terminal.app.screen, screen)
        await terminal.press("escape")
        assert terminal.app.screen is terminal.main

    use(scenario, NARROW)
    assert len(audit.calls) == 1


@pytest.mark.parametrize("size", [WIDE, (120, 29), NARROW])
def test_detail_counts_what_is_missing(audit, size):
    """The detail says that it cannot start, and stops saying it when it can.

    Case: the user finds out what is missing on the day of the audit, or it still says that
        something is missing after completing it.
    Affects: tui.detail.Detail, tui.data.read_data
    How: an audit with four things missing; then one, and then none, without changing the row.
        Only its files change, not what the list shows.
    """
    audit.problems = missing(DETAILS, SCOPE, DETAILS, SCOPE)

    async def scenario(terminal):
        async def change(*problems):
            audit.problems = missing(*problems)
            audit.stamps += 1
            await terminal.refresh()

        assert "Not ready: 4 things missing" in terminal.text
        checks = len(audit.validated)
        await terminal.refresh()
        assert len(audit.validated) == checks
        await change(SCOPE)
        assert "Not ready: 1 thing missing" in terminal.text
        await change()
        assert "Not ready" not in terminal.text

    use(scenario, size)


@pytest.mark.parametrize("size", [WIDE, NARROW])
def test_client_is_only_shown_in_audits(core, size):
    """The detail of an audit has its client, as it was written, and the one of a lab does not.

    Case: a client with markup changes the screen, or a lab shows an empty client.
    Affects: tui.detail.Detail
    How: an audit with a client and another one without it, and a lab.
    """
    core.statuses = [
        engagement("acme-app", kind=Kind.AUDIT),
        engagement("acme-web", kind=Kind.AUDIT, client="[b]ACME[/]"),
        engagement("lab-web"),
        engagement("old-lab", State.NO_WORKSPACE),
    ]

    async def scenario(terminal):
        assert re.search(r"Client +unknown", terminal.text)
        await terminal.press("j")
        assert re.search(r"Client +\[b\]ACME\[/\]", terminal.text)
        for _ in range(2):
            await terminal.press("j")
            assert "Client" not in terminal.text
        rows = [line.replace("│", " ").split() for line in terminal.text.splitlines()[2:6]]
        assert [row[:2] for row in rows] == [
            ["acme-app", "audit"],
            ["acme-web", "audit"],
            ["lab-web", "lab"],
            ["old-lab", "-"],
        ]

    use(scenario, size)


@pytest.mark.parametrize("reason", ["foreign", "mismatched"])
def test_files_of_another_engagement_are_not_offered(core, reason):
    """If the directory is not the one of the container, its details and scope are not changed.

    Case: the scope of an engagement is edited believing that it is the one of another.
    Affects: tui.detail.actions_for, tui.detail.Detail
    How: a stopped engagement whose directory belongs to another one; `e` and `p` do nothing.
    """
    core.statuses = [replace(engagement("acme-web"), **{reason: True})]
    core.problems = missing(SCOPE)

    async def scenario(terminal):
        assert "Edit its details" not in terminal.text
        assert "See its scope" not in terminal.text
        assert "Not ready" not in terminal.text
        await terminal.press("e", "p")
        assert terminal.app.screen is terminal.main

    use(scenario)
    assert core.validated == []
