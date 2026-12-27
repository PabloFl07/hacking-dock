"""The commands that prepare hdock: the host and the images."""

from collections import deque
from pathlib import Path
from typing import Annotated

import typer

from hdock.cli import console
from hdock.constants import APP_NAME
from hdock.core import host, images
from hdock.core.errors import HostError, PodmanError
from hdock.core.host import CheckResult, Fix, Status
from hdock.text import DATE_FORMAT, image_size

# Build lines shown when it fails.
_FAILURE_LINES = 30
# Symbol, color, and singular and plural name of each `setup` result.
_STATUS_STYLES = {
    Status.OK: ("✔", typer.colors.GREEN, "ok", "ok"),
    Status.MISSING: ("✘", typer.colors.RED, "missing", "missing"),
    Status.WARNING: ("!", typer.colors.YELLOW, "warning", "warnings"),
    Status.UNKNOWN: ("?", typer.colors.CYAN, "not checked", "not checked"),
}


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
        on_line = console.note
    try:
        image = images.build(modes.split(","), on_line, base_digest, cache, console.show_step)
    except PodmanError:
        if not verbose:
            for line in last_lines:
                console.note(line)
            console.note("To see the full output, run the command again with --verbose.")
        raise
    typer.echo("Tag:  " + image.tag)
    typer.echo("ID:   " + image.id)
    typer.echo("Size: " + image_size(image))
    typer.echo("Next step: {} create ID --modes {}".format(APP_NAME, ",".join(image.modes)))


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
    console.show_table(rows)


def _offer_fixes(results: list[CheckResult]) -> list[CheckResult]:
    rejected = set()
    fix = host.next_fix(results, rejected)
    while fix is not None:
        console.require_answers(
            "There are fixes to confirm, which requires a terminal. "
            "To see them: {} setup --check".format(APP_NAME)
        )
        _show_fix(fix)
        if console.confirm("Apply this fix?"):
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
    console.warn(fix.warning)
