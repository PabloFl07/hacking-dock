"""How the CLI talks to the user: what it writes, what it asks and how it cancels.

The result of a command goes to stdout. Everything else goes to stderr, so as not to mix with it.
"""

import sys
from typing import NoReturn

import typer

from hdock.cli import line_editor
from hdock.cli.line_editor import Completer
from hdock.core.engagements import ActionResult
from hdock.core.errors import UsageError


def note(text: str) -> None:
    """Something that is not the result."""
    typer.echo(text, err=True)


def warn(message: str | None) -> None:
    """Nothing if it is None, as when the result of an action has no warning."""
    if message is not None:
        note("Warning: " + message)


def show_step(name: str) -> None:
    note(name + "…")


def show_table(rows: list[tuple[str, ...]]) -> None:
    widths = [max(len(value) for value in column) for column in zip(*rows, strict=True)]
    for row in rows:
        cells = [value.ljust(width) for value, width in zip(row, widths, strict=True)]
        typer.echo("  ".join(cells).rstrip())


def show_result(engagement_id: str, result: ActionResult, done: str, unchanged: str) -> None:
    text = unchanged
    if result.changed:
        text = done
    typer.echo("{}: {}".format(engagement_id, text))
    warn(result.warning)


def can_ask() -> bool:
    """Whether there is someone to answer."""
    return sys.stdin.isatty()


def require_answers(reason: str) -> None:
    """Raises `UsageError`, with that reason, if there is nobody to answer."""
    if not can_ask():
        raise UsageError(reason)


def require_terminal(reason: str) -> None:
    """The same, for what takes the whole terminal: the output cannot be redirected either."""
    if not can_ask() or not sys.stdout.isatty():
        raise UsageError(reason)


def ask(question: str, completer: Completer | None = None) -> str:
    """Empty if the user presses Enter, or there is nothing else to read.

    `completer` is what Tab does.
    """
    return _answer(question + " ", completer) or ""


def confirm(question: str) -> bool:
    """Enter means no."""
    return ask(question + " [y/N]").strip().lower() in ("y", "yes")


def confirm_unless_no(question: str) -> bool:
    """Enter means yes. With nothing else to read, no."""
    answer = _answer(question + " [Y/n] ")
    return answer is not None and answer.strip().lower() not in ("n", "no")


def cancel(consequence: str) -> NoReturn:
    note("Cancelled: {}.".format(consequence))
    raise typer.Exit(1)


def _answer(question: str, completer: Completer | None = None) -> str | None:
    """None if there is nothing else to read."""
    try:
        if line_editor.is_usable():
            return line_editor.ask(question, completer)
        typer.echo(question, err=True, nl=False)
        return input()
    except EOFError:
        return None
