"""The commands of every day: create an engagement, work in it and see which ones there are."""

import os
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Annotated

import typer

from hdock.cli import console
from hdock.cli.arguments import EngagementId
from hdock.cli.line_editor import Completer
from hdock.cli.scope import explaining_changes
from hdock.constants import APP_NAME, MAX_IMAGE_AGE_DAYS
from hdock.core import (
    creation,
    engagements,
    images,
    inventory,
    metadata,
    paths,
    readiness,
    scope,
    typed_paths,
    workspaces,
)
from hdock.core.engagements import ActionResult
from hdock.core.errors import HdockError, UsageError
from hdock.core.images import Image
from hdock.core.inventory import EngagementStatus, State
from hdock.core.metadata import AuditDetails, Authorization, Kind
from hdock.text import (
    DATE_FORMAT,
    ago,
    file_size,
    foreign_warning,
    kind_text,
    leftover_warning,
    modes_text,
    ready_lines,
)


def create(
    engagement_id: EngagementId,
    modes: Annotated[
        str | None,
        typer.Option("--modes", metavar="MODES", help="Use the newest image with those modes."),
    ] = None,
    image_reference: Annotated[
        str | None,
        typer.Option("--image", metavar="IMAGE", help="Use this image: its tag or its ID."),
    ] = None,
    description: Annotated[
        str, typer.Option("--description", metavar="TEXT", help="Short description.")
    ] = "",
    kind: Annotated[
        Kind, typer.Option("--type", help="An audit needs an authorization and a scope to start.")
    ] = Kind.LAB,
    authorization: Annotated[
        Path | None,
        typer.Option(
            "--authorization",
            metavar="FILE",
            help="Signed document of an audit. Only its name and SHA-256 are stored.",
        ),
    ] = None,
    client: Annotated[
        str | None, typer.Option("--client", metavar="NAME", help="Client of an audit.")
    ] = None,
    start_day: Annotated[
        str | None,
        typer.Option("--start", metavar="DATE", help="First day of an audit: YYYY-MM-DD."),
    ] = None,
    end_day: Annotated[
        str | None,
        typer.Option("--end", metavar="DATE", help="Expected last day of an audit: YYYY-MM-DD."),
    ] = None,
    scope_file: Annotated[
        Path | None,
        typer.Option("--scope", metavar="FILE", help="Copy this scope.yaml, if it is valid."),
    ] = None,
) -> None:
    """Create an engagement: its working directory and its container, stopped.

    Choose the image with --modes or --image. If anything fails, nothing is left half done.

    With --type audit it asks for the client, the dates and the authorization, unless you give
    them as options. You can leave anything empty and fill it in later with "hdock edit", but it
    will not start until it is complete.
    """
    paths.validate_engagement_id(engagement_id)
    if kind != Kind.AUDIT:
        _reject_audit_options(authorization, client, start_day, end_day)
    metadata.parse_text(description)
    image = _choose_image(modes, image_reference)
    scope_content = None
    if scope_file is not None:
        scope_content = scope.read_prepared(scope_file)
    audit = None
    if kind == Kind.AUDIT:
        given = _given_details(authorization, client, start_day, end_day)
        audit = _complete_details(engagement_id, given)
    engagement = creation.create(engagement_id, image, description, audit, scope_content)
    typer.echo("Engagement: " + engagement.id)
    typer.echo("Image:      " + engagement.image_tag)
    typer.echo("Workspace:  " + str(paths.workspace_dir(engagement.id)))
    if audit is not None:
        validation = readiness.validate(engagement.id)
        if validation.problems:
            console.warn("it will not start until this is complete:\n" + validation.summary)


def start(engagement_id: EngagementId) -> None:
    """Start the container of an engagement.

    If it has none, creates it again with the same image.

    Does not open a shell. If it was already running, does nothing.
    """
    result = explaining_changes(engagement_id, lambda: engagements.start(engagement_id))
    console.show_result(engagement_id, result, "running", "was already running")


def shell(engagement_id: EngagementId) -> None:
    """Open a shell in the container, starting it if it is stopped.

    Your commands are logged. When you exit, the container keeps running.

    Only what you save in /workspace is kept.
    """
    console.require_terminal("The shell needs an interactive terminal, without redirections.")

    def show_ready(result: ActionResult) -> None:
        for line in ready_lines(engagement_id, result):
            console.note(line)

    result = explaining_changes(
        engagement_id,
        lambda: engagements.open_shell(
            engagement_id,
            os.environ.get("TERM", ""),
            os.environ.get("COLORTERM", ""),
            show_ready,
        ),
    )
    console.warn(result.warning)
    if result.running:
        typer.echo(
            "Shell closed. The container of {0} is still running.\n"
            "To stop it, and close all its shells: {1} stop {0}".format(engagement_id, APP_NAME)
        )
    else:
        console.warn("the session was cut off: the container is no longer running.")


def stop(engagement_id: EngagementId) -> None:
    """Stop the container of an engagement and close its shells.

    Deletes nothing: you can start it again.
    """
    result = engagements.stop(engagement_id)
    console.show_result(engagement_id, result, "stopped", "was already stopped")


def ls(
    size: Annotated[
        bool,
        typer.Option("-s", "--size", help="Add the size and last change of each one."),
    ] = False,
) -> None:
    """List the engagements and their state.

    With -s it takes longer, because it goes through all their files.
    """
    statuses = inventory.list_all()
    for foreign in inventory.foreign_dirs():
        console.warn(foreign_warning(foreign))
    for leftover in workspaces.leftovers():
        console.warn(leftover_warning(leftover))
    if not statuses:
        typer.echo(
            "There are no engagements. Create one with: {} create ID --modes MODES".format(APP_NAME)
        )
        return
    header = ("ID", "TYPE", "STATE", "MODES", "IMAGE", "CREATED")
    rows = [_row(status) for status in statuses]
    if size:
        header += ("SIZE", "LAST CHANGE")
        rows = [row + _usage(status) for row, status in zip(rows, statuses, strict=True)]
    console.show_table([header, *rows])
    for status in statuses:
        console.warn(status.warning)
    _suggest_prune(sum(status.state == State.NO_CONTAINER for status in statuses))


def path(engagement_id: EngagementId) -> None:
    """Show where the files of an engagement are.

    To go there: cd "$(hdock path lab-demo)"
    """
    typer.echo(inventory.workspace_path(engagement_id))


def tui() -> None:
    """Open the terminal interface.

    Shows the engagements and the images, and keeps them up to date.
    """
    console.require_terminal("The interface needs an interactive terminal, without redirections.")
    # Textual is slow to import: the other commands must not pay for it.
    from hdock.tui.app import HdockApp

    interface = HdockApp()
    interface.run()
    raise typer.Exit(interface.return_code or 0)


def _choose_image(modes: str | None, reference: str | None) -> Image:
    mode_list = None
    if modes is not None:
        mode_list = modes.split(",")
    image = images.select(mode_list, reference)
    if images.is_outdated(image):
        console.warn(
            "image {} is more than {} days old. You can build a new one with: {} build {}".format(
                image.tag, MAX_IMAGE_AGE_DAYS, APP_NAME, ",".join(image.modes)
            )
        )
    return image


def _reject_audit_options(
    authorization: Path | None, client: str | None, start: str | None, end: str | None
) -> None:
    options = {"--authorization": authorization, "--client": client, "--start": start, "--end": end}
    for name, value in options.items():
        if value is not None:
            raise UsageError("{} is only for audits. Add --type audit.".format(name))


def _given_details(
    authorization: Path | None, client: str | None, start: str | None, end: str | None
) -> AuditDetails:
    """What is known of the audit from the options. An empty one counts as not given."""
    first = None
    last = None
    document = Authorization()
    if client is not None:
        client = metadata.parse_text(client).strip()
    if start:
        first = metadata.parse_day(start)
    if end:
        last = metadata.parse_day(end, not_before=first)
    if authorization is not None:
        document = metadata.identify_document(authorization)
    return AuditDetails(client or None, first, last, document)


def _complete_details(engagement_id: str, given: AuditDetails) -> AuditDetails:
    """Asks for what an audit needs and was not given, if there is somebody to answer."""
    if not console.can_ask():
        return given
    creation.check_available(engagement_id)
    console.note("Press Enter to leave anything empty and fill it in later.")
    client = given.client
    start = given.start
    expected_end = given.expected_end
    document = given.authorization
    if client is None:
        client = _ask_until_valid("Client:", metadata.parse_text)
    if start is None:
        start = _ask_until_valid(
            "Start date (YYYY-MM-DD):",
            lambda answer: metadata.parse_day(answer, not_after=expected_end),
        )
    if expected_end is None:
        expected_end = _ask_until_valid(
            "Expected end date (YYYY-MM-DD):",
            lambda answer: metadata.parse_day(answer, not_before=start),
        )
    if document.document is None:
        found = _ask_until_valid(
            "Signed authorization (path of the file):",
            lambda answer: metadata.identify_document(typed_paths.parse(answer)),
            typed_paths.completions,
        )
        document = found or document
    signer = _ask_until_valid("Who signs it (name and position):", metadata.parse_text)
    contact = _ask_until_valid("Emergency contact (name and phone):", metadata.parse_text)
    return AuditDetails(
        client=client,
        start=start,
        expected_end=expected_end,
        authorization=replace(document, signer=signer, emergency_contact=contact),
    )


def _ask_until_valid[Answer](
    question: str, parse: Callable[[str], Answer], completer: Completer | None = None
) -> Answer | None:
    """None if it is left empty. `completer` is what Tab does."""
    while True:
        answer = console.ask(question, completer).strip()
        if not answer:
            return None
        try:
            return parse(answer)
        except HdockError as error:
            console.warn(str(error))


def _row(status: EngagementStatus) -> tuple[str, ...]:
    image = "-"
    created = "-"
    if status.engagement is not None:
        image = status.engagement.image_tag
    if status.created_at is not None:
        created = status.created_at.strftime(DATE_FORMAT)
    return (
        status.id,
        kind_text(status),
        status.state.value,
        modes_text(status.modes),
        image,
        created,
    )


def _usage(status: EngagementStatus) -> tuple[str, str]:
    if status.state == State.NO_WORKSPACE:
        return "-", "-"
    workspace = workspaces.describe(status)
    return file_size(workspace.size), ago(workspace.idle)


def _suggest_prune(count: int) -> None:
    if count == 0:
        return
    noun = "engagements"
    if count == 1:
        noun = "engagement"
    console.note(
        "{0} {1} without a container. To go on with one: {2} start ID. "
        "To review them and delete them: {2} prune".format(count, noun, APP_NAME)
    )
