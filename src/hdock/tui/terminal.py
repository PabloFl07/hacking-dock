"""The terminal itself, while the interface is not on it: before it, after it or during a shell."""

import os
import signal
import sys

from hdock.core import engagements
from hdock.core.engagements import ActionResult, ShellResult
from hdock.core.errors import HdockError, unexpected
from hdock.core.workspaces import Archive
from hdock.text import archive_lines, archive_warnings, ready_lines


def write(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def write_archive(archive: Archive) -> None:
    """The same as the CLI: there is no longer a dialog to show it."""
    for line in archive_lines(archive):
        write(line)
    for warning in archive_warnings(archive):
        write("Warning: " + warning)


def open_shell(engagement_id: str) -> ShellResult:
    """Lends the terminal to a shell and waits for it, with Textual already suspended.

    Raises `HdockError` however it fails, so that the interface can come back and show it.
    """
    # asyncio takes Ctrl+C to close the application. Here it only interrupts the shell.
    handler = signal.getsignal(signal.SIGINT)
    try:
        signal.signal(signal.SIGINT, signal.default_int_handler)
        return engagements.open_shell(
            engagement_id,
            os.environ.get("TERM", ""),
            os.environ.get("COLORTERM", ""),
            lambda ready: _write_ready(engagement_id, ready),
        )
    except HdockError:
        raise
    except KeyboardInterrupt as error:
        raise HdockError(
            "The shell of {} was interrupted with Ctrl+C.".format(engagement_id)
        ) from error
    except Exception as error:
        raise unexpected(error) from error
    finally:
        signal.signal(signal.SIGINT, handler)


def _write_ready(engagement_id: str, result: ActionResult) -> None:
    """The same as the CLI: the shell is about to take the terminal."""
    for line in ready_lines(engagement_id, result):
        write(line)
