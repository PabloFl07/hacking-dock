"""The details of an engagement: who it is for, when, and who authorizes it."""

from pathlib import Path
from typing import Annotated

import typer

from hdock.cli import console, editing
from hdock.cli.arguments import EngagementId
from hdock.constants import APP_NAME
from hdock.core import metadata_changes
from hdock.core.metadata import Authorization


def edit(
    engagement_id: EngagementId,
    authorization: Annotated[
        Path | None,
        typer.Option(
            "--authorization",
            metavar="FILE",
            help="Only change the signed document: its name and SHA-256. Opens no editor.",
        ),
    ] = None,
) -> None:
    """Change the details of an engagement: client, dates, authorization, description...

    Opens a copy of engagement.yaml in your editor, and saves it if it is valid. Something may be
    missing, but an audit does not start until it is complete. Each change is logged.
    """
    if authorization is not None:
        _set_document(engagement_id, authorization)
    else:
        _edit(engagement_id)


def _edit(engagement_id: str) -> None:
    console.require_answers(
        "Editing needs an interactive terminal. You can change the signed document without one: "
        "{} edit {} --authorization FILE".format(APP_NAME, engagement_id)
    )
    with metadata_changes.open_draft(engagement_id) as draft:
        checked = editing.edit_until_valid(draft)
        differences = draft.differences(checked.content)
        if not differences:
            typer.echo("{}: nothing has changed".format(engagement_id))
            return
        editing.show_differences(differences)
        editing.warn_missing(checked.report)
        editing.confirm_saving()
        warning = draft.save(checked.content)
    typer.echo("{}: details saved".format(engagement_id))
    console.warn(warning)


def _set_document(engagement_id: str, file: Path) -> None:
    change = metadata_changes.set_document(engagement_id, file)
    if change.after == change.before:
        typer.echo("{}: the signed document has not changed".format(engagement_id))
        return
    if change.before.document is not None or change.before.sha256 is not None:
        typer.echo("Before: " + _document_text(change.before))
    typer.echo("Now:    " + _document_text(change.after))
    console.warn(change.warning)


def _document_text(authorization: Authorization) -> str:
    return "{}  SHA-256: {}".format(authorization.document or "-", authorization.sha256 or "-")
