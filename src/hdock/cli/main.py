"""CLI entry point: the options of every command, the index of commands and the errors."""

import sys
import traceback
from collections.abc import Callable
from typing import Annotated

import typer

import hdock
from hdock.cli import cleanup, daily, edit, preparation, scope
from hdock.constants import APP_NAME
from hdock.core.errors import HdockError, unexpected

app = typer.Typer(
    help="Containerized environments for security engagements.",
    no_args_is_help=True,
    add_completion=False,
)

_debug = False


def main() -> None:
    """Runs the CLI and turns errors into a message and an exit code."""
    try:
        app(prog_name=APP_NAME)
    except HdockError as error:
        _fail(str(error), error.exit_code)
    except Exception as error:
        _fail(
            "{}\nTo see the details, run the command again as: {} --debug …".format(
                unexpected(error), APP_NAME
            ),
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


def _add(group: str, name: str, command: Callable[..., None], *examples: str) -> None:
    """`examples` go at the end of its help. Without any, the command alone is the example."""
    title = "Example:"
    if len(examples) > 1:
        title = "Examples:"
    # Each one is its own paragraph, to get its own line.
    lines = [title, *(APP_NAME + " " + example for example in examples or (name,))]
    app.command(name, rich_help_panel=group, epilog="\n\n".join(lines))(command)


# In the order of `hdock --help`, with its groups.
_SETUP = "Setup"
_add(_SETUP, "setup", preparation.setup, "setup", "setup --check")
_add(_SETUP, "build", preparation.build, "build light", "build light --verbose")
_add(_SETUP, "images", preparation.list_images)

_DAILY = "Daily use"
_add(_DAILY, "create", daily.create, "create lab-demo --modes light")
_add(_DAILY, "start", daily.start, "start lab-demo")
_add(_DAILY, "shell", daily.shell, "shell lab-demo")
_add(_DAILY, "stop", daily.stop, "stop lab-demo")
_add(
    _DAILY,
    "edit",
    edit.edit,
    "edit acme-web",
    "edit acme-web --authorization signed.pdf",
)
_add(
    _DAILY,
    "scope",
    scope.scope,
    "scope acme-web",
    'scope acme-web --edit --reason "The client adds a server"',
    'scope acme-web --reason "The client adds a server"',
)
_add(_DAILY, "ls", daily.ls, "ls", "ls -s")
_add(_DAILY, "path", daily.path, "path lab-demo")
_add(_DAILY, "tui", daily.tui)

_CLEANUP = "Closing and cleanup"
_add(
    _CLEANUP,
    "archive",
    cleanup.archive,
    "archive lab-demo",
    "archive lab-demo --dest /media/usb",
)
_add(_CLEANUP, "rm", cleanup.rm, "rm lab-demo", "rm lab-demo --data")
_add(_CLEANUP, "prune", cleanup.prune)
