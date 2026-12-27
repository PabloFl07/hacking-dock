"""CLI entry point."""

import os
import sys
import traceback
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Annotated, NoReturn

import typer

import hdock
from hdock.constants import APP_NAME, MAX_IMAGE_AGE_DAYS
from hdock.core import (
    creation,
    engagements,
    host,
    images,
    inventory,
    metadata,
    paths,
    readiness,
    scope,
    scope_draft,
    workspaces,
)
from hdock.core.documents import Problem
from hdock.core.engagements import ActionResult
from hdock.core.errors import HdockError, HostError, PodmanError, UsageError
from hdock.core.host import CheckResult, Fix, Status
from hdock.core.inventory import EngagementStatus, State
from hdock.core.metadata import AuditDetails, Authorization, Kind
from hdock.core.readiness import UnrecordedScopeError
from hdock.core.scope import Checked
from hdock.core.scope_draft import Draft
from hdock.core.scope_versions import Change
from hdock.core.workspaces import Workspace
from hdock.text import DATE_FORMAT, ago, file_size, image_size, scope_lines

app = typer.Typer(
    help="Containerized environments for security engagements.",
    no_args_is_help=True,
    add_completion=False,
)

# `hdock --help` groups.
_PREPARATION = "Setup"
_DAILY = "Daily use"
_CLEANUP = "Closing and cleanup"


def _examples(*commands: str) -> str:
    """Text at the end of the help. Each example is its own paragraph, to get its own line."""
    title = "Example:"
    if len(commands) > 1:
        title = "Examples:"
    return "\n\n".join([title, *(APP_NAME + " " + command for command in commands)])


EngagementId = Annotated[str, typer.Argument(metavar="ID", help="Engagement identifier.")]

# Build lines shown when it fails.
_FAILURE_LINES = 30
# Symbol, color, and singular and plural name of each `setup` result.
_STATUS_STYLES = {
    Status.OK: ("✔", typer.colors.GREEN, "ok", "ok"),
    Status.MISSING: ("✘", typer.colors.RED, "missing", "missing"),
    Status.WARNING: ("!", typer.colors.YELLOW, "warning", "warnings"),
    Status.UNKNOWN: ("?", typer.colors.CYAN, "not checked", "not checked"),
}

_debug = False


def main() -> None:
    """Runs the CLI and turns errors into a message and an exit code."""
    try:
        app(prog_name=APP_NAME)
    except HdockError as error:
        _fail(str(error), error.exit_code)
    except Exception as error:
        _fail(
            "Unexpected error: {!r}\nTo see the details, run the command again as: "
            "{} --debug …".format(error, APP_NAME),
            HdockError.exit_code,
        )


def _fail(message: str, exit_code: int) -> None:
    if _debug:
        traceback.print_exc()
    typer.echo("Error: " + message, err=True)
    sys.exit(exit_code)


def _show_version(asked: bool) -> None:
    if asked:
        typer.echo("{} {}".format(APP_NAME, hdock.version()))
        raise typer.Exit


@app.callback()
def _global_options(
    debug: Annotated[
        bool, typer.Option("--debug", help="Show the Python traceback if there is an error.")
    ] = False,
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            help="Show the version and exit.",
            is_eager=True,
            callback=_show_version,
        ),
    ] = False,
) -> None:
    global _debug
    _debug = debug


@app.command(rich_help_panel=_PREPARATION, epilog=_examples("setup", "setup --check"))
def setup(
    check: Annotated[
        bool, typer.Option("--check", help="Only report: ask nothing and change nothing.")
    ] = False,
) -> None:
    """Check the host and offer fixes.

    Shows the commands of each fix and asks for confirmation before running them.

    Exits with 3 if something essential is missing.
    """
    results = host.check()
    typer.secho("Host status\n", bold=True)
    _show_checks(results, with_fixes=check)
    _show_summary(results)
    if not check:
        results = _offer_fixes(results)
    elif host.next_fix(results, set()) is not None:
        typer.echo("To apply the fixes (→): {} setup".format(APP_NAME))
    if not host.is_ready(results):
        raise HostError("The host is not ready. Something essential is missing.")
    typer.secho("The host is ready.", fg=typer.colors.GREEN, bold=True)


def _offer_fixes(results: list[CheckResult]) -> list[CheckResult]:
    rejected = set()
    fix = host.next_fix(results, rejected)
    while fix is not None:
        if not sys.stdin.isatty():
            raise UsageError(
                "There are fixes to confirm, which requires a terminal. "
                "To see them: {} setup --check".format(APP_NAME)
            )
        _show_fix(fix)
        if _confirm("Apply this fix?"):
            previous = results
            results = host.apply(fix)
            _show_checks([result for result in results if result not in previous])
        else:
            rejected.add(fix.check)
        fix = host.next_fix(results, rejected)
    return results


def _show_checks(results: list[CheckResult], with_fixes: bool = False) -> None:
    width = max((len(result.name) for result in results), default=0)
    home = str(Path.home()) + "/"
    for result in results:
        symbol, color, _, _ = _STATUS_STYLES[result.status]
        mark = typer.style(symbol, fg=color, bold=True)
        # Shortened only here: commands are shown with the exact path.
        message = result.message.replace(home, "~/")
        typer.echo("  {} {}  {}".format(mark, result.name.ljust(width), message))
        if with_fixes and result.fix is not None:
            for step in result.fix.steps:
                typer.secho("      → " + step.command, fg=typer.colors.CYAN)
            if result.fix.warning is not None:
                typer.secho("      Warning: " + result.fix.warning, fg=typer.colors.YELLOW)


def _show_summary(results: list[CheckResult]) -> None:
    parts = []
    for status, (_, color, singular, plural) in _STATUS_STYLES.items():
        count = sum(result.status == status for result in results)
        name = plural
        if count == 1:
            name = singular
        if count > 0:
            parts.append(typer.style("{} {}".format(count, name), fg=color))
    typer.echo("\n  " + " · ".join(parts) + "\n")


def _show_fix(fix: Fix) -> None:
    typer.secho('Fix for "{}"'.format(fix.check), bold=True, err=True)
    for step in fix.steps:
        typer.secho("  → " + step.command, fg=typer.colors.CYAN, err=True)
    if fix.warning is not None:
        _warn(fix.warning)


@app.command(rich_help_panel=_PREPARATION, epilog=_examples("build light", "build light --verbose"))
def build(
    modes: Annotated[
        str, typer.Argument(metavar="MODES", help="One or more, separated by commas.")
    ],
    base_digest: Annotated[
        str | None,
        typer.Option(metavar="DIGEST", help="Digest of the Kali image to start from, sha256:…"),
    ] = None,
    cache: Annotated[
        bool, typer.Option("--cache", help="Reuse earlier layers. For development only.")
    ] = False,
    verbose: Annotated[
        bool, typer.Option("--verbose", help="Show all of Podman's output.")
    ] = False,
) -> None:
    """Build an image with the tools of those modes.

    Downloads today's versions, so it needs network access and takes a few minutes. Earlier
    images, and the engagements that use them, do not change.
    """
    last_lines = deque(maxlen=_FAILURE_LINES)
    on_line = last_lines.append
    if verbose:
        on_line = _show_progress
    try:
        image = images.build(modes.split(","), on_line, base_digest, cache, _show_step)
    except PodmanError:
        if not verbose:
            for line in last_lines:
                _show_progress(line)
            _show_progress("To see the full output, run the command again with --verbose.")
        raise
    typer.echo("Tag:  " + image.tag)
    typer.echo("ID:   " + image.id)
    typer.echo("Size: " + image_size(image))
    typer.echo("Next step: {} create ID --modes {}".format(APP_NAME, ",".join(image.modes)))


@app.command("images", rich_help_panel=_PREPARATION, epilog=_examples("images"))
def list_images() -> None:
    """List the images you have built, newest first.

    Use the tag or the ID to choose one when creating an engagement.
    """
    found = images.list_all()
    if not found:
        typer.echo("There are no images. Build one with: {} build MODES".format(APP_NAME))
        return
    rows = [("TAG", "MODES", "CREATED", "SIZE", "ID")]
    for image in found:
        created = image.built_at.strftime(DATE_FORMAT)
        rows.append((image.tag, ",".join(image.modes), created, image_size(image), image.short_id))
    _show_table(rows)


@app.command(rich_help_panel=_DAILY, epilog=_examples("create lab-demo --modes light"))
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
    scope_file: Annotated[
        Path | None,
        typer.Option("--scope", metavar="FILE", help="Copy this scope.yaml, if it is valid."),
    ] = None,
) -> None:
    """Create an engagement: its working directory and its container, stopped.

    Choose the image with --modes or --image. If anything fails, nothing is left half done.

    With --type audit it asks for the client, the dates and the authorization. You can leave
    anything empty and fill it in later, but it will not start until it is complete.
    """
    paths.validate_engagement_id(engagement_id)
    if authorization is not None and kind != Kind.AUDIT:
        raise UsageError("--authorization is only for audits. Add --type audit.")
    metadata.parse_text(description)
    mode_list = None
    if modes is not None:
        mode_list = modes.split(",")
    image = images.select(mode_list, image_reference)
    if images.is_outdated(image):
        _warn(
            "image {} is more than {} days old. You can build a new one with: {} build {}".format(
                image.tag, MAX_IMAGE_AGE_DAYS, APP_NAME, ",".join(image.modes)
            )
        )
    scope_content = None
    if scope_file is not None:
        scope_content = scope.read_prepared(scope_file)
    audit = None
    if kind == Kind.AUDIT:
        document = Authorization()
        if authorization is not None:
            document = metadata.identify_document(authorization)
        audit = AuditDetails(authorization=document)
        if sys.stdin.isatty():
            creation.check_available(engagement_id)
            audit = _ask_audit_details(document)
    engagement = creation.create(engagement_id, image, description, audit, scope_content)
    typer.echo("Engagement: " + engagement.id)
    typer.echo("Image:      " + engagement.image_tag)
    typer.echo("Workspace:  " + str(paths.workspace_dir(engagement.id)))
    if audit is not None:
        validation = readiness.validate(engagement.id)
        if validation.problems:
            _warn("it will not start until this is complete:\n" + validation.summary)


@app.command(rich_help_panel=_DAILY, epilog=_examples("start lab-demo"))
def start(engagement_id: EngagementId) -> None:
    """Start the container of an engagement.

    If it has none, creates it again with the same image.

    Does not open a shell. If it was already running, does nothing.
    """
    result = _explaining_scope(engagement_id, lambda: engagements.start(engagement_id))
    _show_result(engagement_id, result, "running", "was already running")


@app.command(rich_help_panel=_DAILY, epilog=_examples("shell lab-demo"))
def shell(engagement_id: EngagementId) -> None:
    """Open a shell in the container, starting it if it is stopped.

    Your commands are logged. When you exit, the container keeps running.

    Only what you save in /workspace is kept.
    """
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise UsageError("The shell needs an interactive terminal, without redirections.")
    result = _explaining_scope(
        engagement_id,
        lambda: engagements.open_shell(
            engagement_id,
            os.environ.get("TERM", ""),
            os.environ.get("COLORTERM", ""),
            lambda ready: _show_ready(engagement_id, ready),
        ),
    )
    if result.warning is not None:
        _warn(result.warning)
    if result.running:
        typer.echo(
            "Shell closed. The container of {0} is still running.\n"
            "To stop it, and close all its shells: {1} stop {0}".format(engagement_id, APP_NAME)
        )
    else:
        _warn("the session was cut off: the container is no longer running.")


@app.command(rich_help_panel=_DAILY, epilog=_examples("stop lab-demo"))
def stop(engagement_id: EngagementId) -> None:
    """Stop the container of an engagement and close its shells.

    Deletes nothing: you can start it again.
    """
    result = engagements.stop(engagement_id)
    _show_result(engagement_id, result, "stopped", "was already stopped")


@app.command(
    "scope",
    rich_help_panel=_DAILY,
    epilog=_examples(
        "scope acme-web",
        'scope acme-web --edit --reason "The client adds a server"',
        'scope acme-web --reason "The client adds a server"',
    ),
)
def scope_command(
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
        _edit_scope(engagement_id, reason)
    elif reason is not None:
        _record_scope(engagement_id, reason)
    else:
        _show_scope(engagement_id)


@app.command(rich_help_panel=_DAILY, epilog=_examples("ls", "ls -s"))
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
    _warn_foreign_dirs()
    if not statuses:
        typer.echo(
            "There are no engagements. Create one with: {} create ID --modes MODES".format(APP_NAME)
        )
        return
    header = ("ID", "STATE", "MODES", "IMAGE", "CREATED")
    rows = [_row(status) for status in statuses]
    if size:
        header += ("SIZE", "LAST CHANGE")
        rows = [row + _usage(status) for row, status in zip(rows, statuses, strict=True)]
    _show_table([header, *rows])
    for status in statuses:
        if status.warning is not None:
            _warn(status.warning)
    _suggest_prune(sum(status.state == State.NO_CONTAINER for status in statuses))


@app.command(rich_help_panel=_DAILY, epilog=_examples("tui"))
def tui() -> None:
    """Open the terminal interface.

    Shows the engagements and the images, and keeps them up to date.
    """
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise UsageError("The interface needs an interactive terminal, without redirections.")
    # Textual is slow to import: the other commands must not pay for it.
    from hdock.tui.app import HdockApp

    interface = HdockApp()
    interface.run()
    raise typer.Exit(interface.return_code or 0)


@app.command(
    rich_help_panel=_CLEANUP,
    epilog=_examples("archive lab-demo", "archive lab-demo --dest /media/usb"),
)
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
    _show_step("Archiving")
    result = workspaces.archive(engagement_id, destination)
    typer.echo("Archive: " + str(result.path))
    typer.echo("SHA-256: " + result.sha256)
    _warn("the archive is not encrypted.")
    if result.skipped:
        _warn("a zip cannot hold these items, so they are not in it: " + ", ".join(result.skipped))
    if result.renamed:
        _warn(
            "a zip cannot hold these names, so they are written like this: "
            + ", ".join(result.renamed)
        )
    if not _offer_deletion_after_archive(engagement_id):
        typer.echo("The engagement is kept: " + str(paths.workspace_dir(engagement_id)))


@app.command(rich_help_panel=_CLEANUP, epilog=_examples("rm lab-demo", "rm lab-demo --data"))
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
        _require_terminal()
        workspace = workspaces.check_deletable(engagement_id)
        if workspace is not None:
            if not _offer_deletion(workspace):
                typer.echo("Cancelled: nothing was deleted.", err=True)
                raise typer.Exit(1)
            return
        _warn("{} has no directory: only its container can be deleted.".format(engagement_id))
    status = inventory.get_status(engagement_id)
    if status.state != State.NO_CONTAINER and not yes:
        _confirm_removal(engagement_id)
    result = engagements.remove_container(engagement_id)
    _show_result(engagement_id, result, "container deleted", "had no container already")
    if status.state != State.NO_WORKSPACE:
        typer.echo("The workspace is kept: " + str(paths.workspace_dir(engagement_id)))
        if not status.foreign:
            typer.echo("To use it again: {} start {}".format(APP_NAME, engagement_id))


@app.command(rich_help_panel=_CLEANUP, epilog=_examples("prune"))
def prune() -> None:
    """Review the engagements without a container and offer to delete them.

    They come one at a time, oldest first. To delete one you have to type its name; press Enter
    to keep it.

    Engagements that have a container are not touched.
    """
    _require_terminal()
    deleted = 0
    kept = 0
    skipped = 0
    for item in workspaces.list_all():
        if item.has_container:
            skipped += 1
            continue
        try:
            workspace = workspaces.check_deletable(item.id)
        except HdockError as error:
            _warn(str(error))
            kept += 1
            continue
        if workspace is not None and _offer_deletion(workspace):
            deleted += 1
        else:
            kept += 1
    typer.echo(
        "Deleted: {}. Kept: {}. With a container, not reviewed: {}.".format(deleted, kept, skipped)
    )


def _explaining_scope[Result](engagement_id: str, operation: Callable[[], Result]) -> Result:
    """If the scope is not recorded, asks for a reason, records it and goes on."""
    try:
        return operation()
    except UnrecordedScopeError as error:
        if not sys.stdin.isatty():
            raise
        change = error.change
    _warn(change.description + ".")
    _show_change(change)
    reason = _ask_reason()
    status = readiness.record_scope(engagement_id, reason, expected=change.sha256)
    if status.warning is not None:
        _warn(status.warning)
    return operation()


def _show_scope(engagement_id: str) -> None:
    status = readiness.scope_status(engagement_id)
    checked = status.checked
    if checked.scope is not None:
        for line in scope_lines(checked.scope):
            typer.echo(line)
    for warning in checked.report.warnings:
        _warn("{}.".format(warning))
    if status.change is not None:
        if status.change.needs_reason:
            _warn("{}. Record it with --reason.".format(status.change.description))
            _show_change(status.change)
        else:
            # Without the differences: they would be the whole template.
            _warn("this version is not recorded yet. It will be when the engagement starts.")
    if checked.report.problems:
        raise HdockError(
            "The scope is not valid. Fix this in {}:\n{}".format(
                status.file, _listed(checked.report.problems)
            )
        )


def _record_scope(engagement_id: str, reason: str) -> None:
    status = readiness.record_scope(engagement_id, reason)
    if status.change is None:
        typer.echo(
            "{}: there is nothing to record, the scope has not changed".format(engagement_id)
        )
        return
    _show_change(status.change)
    typer.echo("{}: scope recorded".format(engagement_id))
    if status.warning is not None:
        _warn(status.warning)
    _warn_missing(status.checked.report.problems)


def _edit_scope(engagement_id: str, reason: str | None) -> None:
    if not sys.stdin.isatty():
        raise UsageError(
            "Editing needs an interactive terminal. You can edit the file yourself and record it "
            'with: {} scope {} --reason "…"'.format(APP_NAME, engagement_id)
        )
    with scope_draft.open_draft(engagement_id) as draft:
        checked = _edit_until_valid(draft)
        change = draft.change(checked.content)
        if change is not None:
            _show_change(change)
        elif draft.is_modified(checked.content):
            typer.echo("This goes back to the version recorded last.", err=True)
        else:
            typer.echo("{}: the scope has not changed".format(engagement_id))
            return
        _warn_missing(checked.report.problems)
        if not _confirm("Save it?"):
            _cancel("nothing was saved")
        reason = (reason or "").strip()
        if change is not None and change.needs_reason and not reason:
            reason = _ask_reason()
        warning = draft.save(checked.content, change, reason or None)
    typer.echo("{}: scope saved".format(engagement_id))
    if warning is not None:
        _warn(warning)


def _edit_until_valid(draft: Draft) -> Checked:
    """What is missing in an audit can wait: only the mistakes send back to the editor."""
    while True:
        draft.edit()
        checked = draft.check()
        if checked.scope is not None:
            return checked
        _warn("this is wrong, so it cannot be saved:\n" + _listed(checked.report.problems))
        if not _go_back_to_editor():
            _cancel("nothing was saved")


def _go_back_to_editor() -> bool:
    """Enter means yes: the opposite loses what was typed."""
    question = "Go back to the editor? If you answer no, what you typed is lost. [Y/n] "
    typer.echo(question, err=True, nl=False)
    try:
        answer = input()
    except EOFError:
        return False
    return answer.strip().lower() not in ("n", "no")


def _ask_reason() -> str:
    reason = _ask("What is the reason? Leave it empty to cancel:").strip()
    if not reason:
        _cancel("nothing was changed or started")
    return reason


def _cancel(consequence: str) -> NoReturn:
    typer.echo("Cancelled: {}.".format(consequence), err=True)
    raise typer.Exit(1)


def _show_change(change: Change) -> None:
    if change.previous is None:
        typer.echo("This is the scope now:", err=True)
    elif change.before is None:
        text = "There is no copy of the previous version to compare it with. This is all of it:"
        typer.echo(text, err=True)
    for line in change.lines:
        color = None
        if change.before is not None and line.startswith("+"):
            color = typer.colors.GREEN
        elif change.before is not None and line.startswith("-"):
            color = typer.colors.RED
        typer.secho("  " + line, fg=color, err=True)


def _warn_missing(problems: Sequence[Problem]) -> None:
    if problems:
        _warn("the audit will not start until this is complete:\n" + _listed(problems))


def _listed(problems: Sequence[Problem]) -> str:
    return "\n".join("  " + str(problem) for problem in problems)


def _ask_audit_details(document: Authorization) -> AuditDetails:
    """Asks for what an audit needs. The document only if it was not given."""
    typer.echo("Press Enter to leave anything empty and fill it in later.", err=True)
    client = _ask_until_valid("Client:", metadata.parse_text)
    start = _ask_until_valid("Start date (YYYY-MM-DD):", metadata.parse_day)
    expected_end = _ask_until_valid(
        "Expected end date (YYYY-MM-DD):",
        lambda answer: metadata.parse_day(answer, not_before=start),
    )
    if document.document is None:
        found = _ask_until_valid(
            "Signed authorization (path of the file):",
            lambda answer: metadata.identify_document(Path(answer)),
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


def _ask_until_valid[Answer](question: str, parse: Callable[[str], Answer]) -> Answer | None:
    """None if it is left empty."""
    while True:
        answer = _ask(question).strip()
        if not answer:
            return None
        try:
            return parse(answer)
        except HdockError as error:
            _warn(str(error))


def _show_ready(engagement_id: str, result: ActionResult) -> None:
    """Before a shell takes the terminal."""
    if result.changed:
        typer.echo("{}: running".format(engagement_id), err=True)
    if result.warning is not None:
        _warn(result.warning)


def _require_terminal() -> None:
    if not sys.stdin.isatty():
        raise UsageError("Confirming requires a terminal, so nothing is deleted.")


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
    typer.echo(
        "{0} {1} without a container. To go on with one: {2} start ID. "
        "To review them and delete them: {2} prune".format(count, noun, APP_NAME),
        err=True,
    )


def _offer_deletion_after_archive(engagement_id: str) -> bool:
    """Offers to delete what was just archived. If there is a container, asks twice."""
    if not sys.stdin.isatty():
        return False
    try:
        workspace = workspaces.check_deletable(engagement_id)
    except HdockError as error:
        _warn(str(error))
        return False
    if workspace is None:
        return False
    if workspace.has_container and not _confirm("Also delete the engagement and its container?"):
        return False
    return _offer_deletion(workspace)


def _offer_deletion(workspace: Workspace) -> bool:
    """Shows what would be lost and deletes it if the user types the exact name."""
    typer.secho("\n" + workspace.id, bold=True, err=True)
    typer.echo("  Created:     " + ago(workspace.age), err=True)
    typer.echo("  Last change: " + ago(workspace.idle), err=True)
    typer.echo(
        "  Contents:    {} files, {}".format(workspace.files, file_size(workspace.size)), err=True
    )
    typer.echo("  Directory:   " + str(workspace.path), err=True)
    if workspace.has_container:
        typer.echo("  Container:   " + workspace.state.value, err=True)
        _warn("anything in the container outside /workspace is lost too.")
    _warn("all its contents will be deleted, and this cannot be undone.")
    question = "To delete it, type its name; to keep it, press Enter:"
    if _ask(question) != workspace.id:
        return False
    workspaces.delete(workspace.id)
    typer.echo("{}: engagement deleted".format(workspace.id))
    return True


def _confirm_removal(engagement_id: str) -> None:
    if not sys.stdin.isatty():
        raise UsageError("Confirming requires a terminal. Add --yes to delete it.")
    _warn("anything in the container outside /workspace will be lost.")
    if not _confirm("Delete the container of {}?".format(engagement_id)):
        typer.echo("Cancelled: nothing was deleted.", err=True)
        raise typer.Exit(1)


def _confirm(question: str) -> bool:
    return _ask(question + " [y/N]").strip().lower() in ("y", "yes")


def _ask(question: str) -> str:
    typer.echo(question + " ", err=True, nl=False)
    try:
        return input()
    except EOFError:
        return ""


def _show_table(rows: list[tuple[str, ...]]) -> None:
    widths = [max(len(value) for value in column) for column in zip(*rows, strict=True)]
    for row in rows:
        cells = [value.ljust(width) for value, width in zip(row, widths, strict=True)]
        typer.echo("  ".join(cells).rstrip())


def _row(status: EngagementStatus) -> tuple[str, str, str, str, str]:
    modes = ",".join(status.modes)
    if not modes:
        modes = "-"
    image = "-"
    created = "-"
    if status.engagement is not None:
        image = status.engagement.image_tag
    if status.created_at is not None:
        created = status.created_at.strftime(DATE_FORMAT)
    return status.id, status.state.value, modes, image, created


def _show_result(engagement_id: str, result: ActionResult, done: str, unchanged: str) -> None:
    if result.changed:
        typer.echo("{}: {}".format(engagement_id, done))
    else:
        typer.echo("{}: {}".format(engagement_id, unchanged))
    if result.warning is not None:
        _warn(result.warning)


def _warn_foreign_dirs() -> None:
    for foreign in inventory.foreign_dirs():
        _warn(
            "{} is not an {} workspace ({}), so it is ignored.".format(
                foreign.path.name, APP_NAME, foreign.reason
            )
        )


def _warn(message: str) -> None:
    typer.echo("Warning: " + message, err=True)


def _show_step(name: str) -> None:
    typer.echo(name + "…", err=True)


def _show_progress(line: str) -> None:
    typer.echo(line, err=True)
