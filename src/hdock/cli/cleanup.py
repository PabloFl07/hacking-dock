"""The commands that finish with an engagement: archive it and delete it."""

from pathlib import Path
from typing import Annotated

import typer

from hdock.cli import console
from hdock.cli.arguments import EngagementId
from hdock.constants import APP_NAME
from hdock.core import engagements, inventory, paths, workspaces
from hdock.core.errors import HdockError, UsageError
from hdock.core.inventory import State
from hdock.core.workspaces import Leftover, Workspace
from hdock.text import ago, archive_lines, archive_warnings, file_size

_NOBODY_TO_CONFIRM = "Confirming requires a terminal, so nothing is deleted."


def archive(
    engagement_id: EngagementId,
    destination: Annotated[
        Path | None,
        typer.Option("--dest", metavar="DIR", help="Where to save it. Downloads by default."),
    ] = None,
) -> None:
    """Save the data of an engagement to a zip and offer to delete the engagement.

    Checks the zip before offering, and deletes nothing unless you confirm. It is not encrypted.

    The container must be stopped.
    """
    console.show_step("Archiving")
    result = workspaces.archive(engagement_id, destination)
    for line in archive_lines(result):
        typer.echo(line)
    for warning in archive_warnings(result):
        console.warn(warning)
    if not _offer_deletion_after_archive(engagement_id):
        typer.echo("The engagement is kept: " + str(paths.workspace_dir(engagement_id)))


def rm(
    engagement_id: EngagementId,
    data: Annotated[
        bool,
        typer.Option("--data", help="Also delete the data. You have to type the name."),
    ] = False,
    yes: Annotated[
        bool, typer.Option("--yes", help="Do not ask for confirmation. Not valid with --data.")
    ] = False,
) -> None:
    """Delete the container of an engagement and keep its data.

    Anything in the container outside /workspace is lost.

    With --data, it also deletes the engagement's directory. This cannot be undone.
    """
    if data and yes:
        raise UsageError(
            "--yes is not valid with --data: to delete the data you have to type the name."
        )
    if data:
        console.require_answers(_NOBODY_TO_CONFIRM)
        workspace = workspaces.check_deletable(engagement_id)
        if workspace is not None:
            if not _offer_deletion(workspace):
                console.cancel("nothing was deleted")
            return
        console.warn(
            "{} has no directory: only its container can be deleted.".format(engagement_id)
        )
    _remove_container(engagement_id, ask=not yes)


def prune() -> None:
    """Review the engagements without a container, and offer to delete them.

    They come one at a time, oldest first. To delete one you have to type its name; press Enter
    to keep it.

    Engagements that have a container are not touched.

    Then come the leftovers of operations that were interrupted, such as a zip half written.
    """
    console.require_answers(_NOBODY_TO_CONFIRM)
    deleted = 0
    kept = 0
    skipped = 0
    for item in workspaces.list_all():
        if item.has_container:
            skipped += 1
        elif _offer_deletion_if_possible(item.id):
            deleted += 1
        else:
            kept += 1
    typer.echo(
        "Deleted: {}. Kept: {}. With a container, not reviewed: {}.".format(deleted, kept, skipped)
    )
    _review_leftovers()


def _review_leftovers() -> None:
    found = workspaces.leftovers()
    if not found:
        return
    deleted = sum(_offer_leftover(leftover) for leftover in found)
    typer.echo("Leftovers deleted: {}. Kept: {}.".format(deleted, len(found) - deleted))


def _offer_leftover(leftover: Leftover) -> bool:
    typer.secho("\nLeft behind by an interrupted " + leftover.origin, bold=True, err=True)
    console.note("  Path:        " + str(leftover.path))
    console.note("  Size:        " + file_size(leftover.size))
    console.note("  Last change: " + ago(leftover.age))
    if not console.confirm("Delete it? This cannot be undone."):
        return False
    try:
        workspaces.delete_leftover(leftover)
    except HdockError as error:
        console.warn(str(error))
        return False
    return True


def _remove_container(engagement_id: str, ask: bool) -> None:
    status = inventory.get_status(engagement_id)
    if status.state != State.NO_CONTAINER and ask:
        console.require_answers("Confirming requires a terminal. Add --yes to delete it.")
        console.warn("anything in the container outside /workspace will be lost.")
        if not console.confirm("Delete the container of {}?".format(engagement_id)):
            console.cancel("nothing was deleted")
    result = engagements.remove_container(engagement_id)
    console.show_result(engagement_id, result, "container deleted", "had no container already")
    if status.state != State.NO_WORKSPACE:
        typer.echo("The workspace is kept: " + str(paths.workspace_dir(engagement_id)))
        if not status.foreign:
            typer.echo("To use it again: {} start {}".format(APP_NAME, engagement_id))


def _offer_deletion_after_archive(engagement_id: str) -> bool:
    """Offers to delete what was just archived. If there is a container, asks twice."""
    if not console.can_ask():
        return False
    workspace = _deletable(engagement_id)
    if workspace is None:
        return False
    if workspace.has_container and not console.confirm(
        "Also delete the engagement and its container?"
    ):
        return False
    return _offer_deletion(workspace)


def _offer_deletion_if_possible(engagement_id: str) -> bool:
    workspace = _deletable(engagement_id)
    return workspace is not None and _offer_deletion(workspace)


def _deletable(engagement_id: str) -> Workspace | None:
    """What would be lost. None if there is nothing to delete, or it cannot be: it says why."""
    try:
        return workspaces.check_deletable(engagement_id)
    except HdockError as error:
        console.warn(str(error))
        return None


def _offer_deletion(workspace: Workspace) -> bool:
    """Shows what would be lost and deletes it if the user types the exact name."""
    typer.secho("\n" + workspace.id, bold=True, err=True)
    console.note("  Created:     " + ago(workspace.age))
    console.note("  Last change: " + ago(workspace.idle))
    console.note("  Contents:    {} files, {}".format(workspace.files, file_size(workspace.size)))
    console.note("  Directory:   " + str(workspace.path))
    if workspace.has_container:
        console.note("  Container:   " + workspace.state.value)
        console.warn("anything in the container outside /workspace is lost too.")
    console.warn("all its contents will be deleted, and this cannot be undone.")
    if console.ask("To delete it, type its name; to keep it, press Enter:") != workspace.id:
        return False
    workspaces.delete(workspace.id)
    typer.echo("{}: engagement deleted".format(workspace.id))
    return True
