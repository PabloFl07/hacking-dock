"""The scope of an engagement: show it, edit it and record why it changes."""

from collections.abc import Callable
from typing import Annotated

import typer

from hdock.cli import console
from hdock.cli.arguments import EngagementId
from hdock.constants import APP_NAME
from hdock.core import readiness, scope_draft
from hdock.core.documents import Report
from hdock.core.errors import HdockError
from hdock.core.readiness import UnrecordedScopeError
from hdock.core.scope import Checked
from hdock.core.scope_draft import Draft
from hdock.core.scope_versions import Change
from hdock.text import scope_lines


def scope(
    engagement_id: EngagementId,
    edit: Annotated[
        bool, typer.Option("--edit", help="Open it in your editor, and save it if it is valid.")
    ] = False,
    reason: Annotated[
        str | None,
        typer.Option(
            "--reason",
            metavar="TEXT",
            help="Why it changes. Without --edit, records what you have changed by hand.",
        ),
    ] = None,
) -> None:
    """Show what may be tested, change it, or record that you have changed it.

    Every version is kept, with its date and its reason. The reason is only needed once the
    engagement has been started for the first time.
    """
    if edit:
        _edit(engagement_id, reason)
    elif reason is not None:
        _record(engagement_id, reason)
    else:
        _show(engagement_id)


def explaining_changes[Result](engagement_id: str, operation: Callable[[], Result]) -> Result:
    """If the scope is not recorded, asks for a reason, records it and goes on."""
    try:
        return operation()
    except UnrecordedScopeError as error:
        if not console.can_ask():
            raise
        change = error.change
    console.warn(change.description + ".")
    _show_change(change)
    reason = _ask_reason()
    status = readiness.record_scope(engagement_id, reason, expected=change.sha256)
    console.warn(status.warning)
    return operation()


def _show(engagement_id: str) -> None:
    status = readiness.scope_status(engagement_id)
    checked = status.checked
    if checked.scope is not None:
        for line in scope_lines(checked.scope):
            typer.echo(line)
    for warning in checked.report.warnings:
        console.warn("{}.".format(warning))
    if status.change is not None:
        if status.change.needs_reason:
            console.warn("{}. Record it with --reason.".format(status.change.description))
            _show_change(status.change)
        else:
            # Without the differences: they would be the whole template.
            console.warn("this version is not recorded yet. It will be when the engagement starts.")
    if checked.report.problems:
        raise HdockError(
            "The scope is not valid. Fix this in {}:\n{}".format(
                status.file, checked.report.listing
            )
        )


def _record(engagement_id: str, reason: str) -> None:
    status = readiness.record_scope(engagement_id, reason)
    if status.change is None:
        typer.echo(
            "{}: there is nothing to record, the scope has not changed".format(engagement_id)
        )
        return
    _show_change(status.change)
    typer.echo("{}: scope recorded".format(engagement_id))
    console.warn(status.warning)
    _warn_missing(status.checked.report)


def _edit(engagement_id: str, reason: str | None) -> None:
    console.require_answers(
        "Editing needs an interactive terminal. You can edit the file yourself and record it "
        'with: {} scope {} --reason "…"'.format(APP_NAME, engagement_id)
    )
    with scope_draft.open_draft(engagement_id) as draft:
        checked = _edit_until_valid(draft)
        change = draft.change(checked.content)
        if change is not None:
            _show_change(change)
        elif draft.is_modified(checked.content):
            console.note("This goes back to the version recorded last.")
        else:
            typer.echo("{}: the scope has not changed".format(engagement_id))
            return
        _warn_missing(checked.report)
        if not console.confirm("Save it?"):
            console.cancel("nothing was saved")
        reason = (reason or "").strip()
        if change is not None and change.needs_reason and not reason:
            reason = _ask_reason()
        warning = draft.save(checked.content, change, reason or None)
    typer.echo("{}: scope saved".format(engagement_id))
    console.warn(warning)


def _edit_until_valid(draft: Draft) -> Checked:
    """What is missing in an audit can wait: only the mistakes send back to the editor."""
    while True:
        draft.edit()
        checked = draft.check()
        if checked.scope is not None:
            return checked
        console.warn("this is wrong, so it cannot be saved:\n" + checked.report.listing)
        # Enter goes back: the opposite loses what was typed.
        if not console.confirm_unless_no(
            "Go back to the editor? If you answer no, what you typed is lost."
        ):
            console.cancel("nothing was saved")


def _ask_reason() -> str:
    reason = console.ask("What is the reason? Leave it empty to cancel:").strip()
    if not reason:
        console.cancel("nothing was changed or started")
    return reason


def _show_change(change: Change) -> None:
    if change.previous is None:
        console.note("This is the scope now:")
    elif change.before is None:
        console.note(
            "There is no copy of the previous version to compare it with. This is all of it:"
        )
    for line in change.lines:
        color = None
        if change.before is not None and line.startswith("+"):
            color = typer.colors.GREEN
        elif change.before is not None and line.startswith("-"):
            color = typer.colors.RED
        typer.secho("  " + line, fg=color, err=True)


def _warn_missing(report: Report) -> None:
    if report.problems:
        console.warn("the audit will not start until this is complete:\n" + report.listing)
