"""What the commands that open the user's editor have in common."""

from typing import Protocol

import typer

from hdock.cli import console
from hdock.core.documents import Report


class Edited(Protocol):
    """What the editor left, already checked."""

    @property
    def report(self) -> Report: ...

    @property
    def has_mistakes(self) -> bool: ...


class Draft[Result: Edited](Protocol):
    """A private copy of a file."""

    def edit(self) -> None: ...

    def check(self) -> Result: ...


def edit_until_valid[Result: Edited](draft: Draft[Result]) -> Result:
    """What is missing in an audit can wait: only the mistakes send back to the editor."""
    while True:
        draft.edit()
        checked = draft.check()
        if not checked.has_mistakes:
            return checked
        console.warn("this is wrong, so it cannot be saved:\n" + checked.report.listing)
        # Enter goes back: the opposite loses what was typed.
        if not console.confirm_unless_no(
            "Go back to the editor? If you answer no, what you typed is lost."
        ):
            console.cancel("nothing was saved")


def show_differences(lines: tuple[str, ...]) -> None:
    for line in lines:
        color = None
        if line.startswith("+"):
            color = typer.colors.GREEN
        elif line.startswith("-"):
            color = typer.colors.RED
        typer.secho("  " + line, fg=color, err=True)


def warn_missing(report: Report) -> None:
    if report.problems:
        console.warn("the audit will not start until this is complete:\n" + report.listing)


def confirm_saving() -> None:
    if not console.confirm("Save it?"):
        console.cancel("nothing was saved")
