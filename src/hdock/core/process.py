"""Runs external programs. It is the only module that imports `subprocess`.

A non-zero exit code is not an error here: the caller interprets it.
"""

import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from hdock.constants import APP_NAME
from hdock.core.errors import HostError

# Seconds to wait after Ctrl+C before killing the process.
STOP_TIMEOUT = 10.0
# Seconds that a program started with `launch` is watched, in case it fails.
LAUNCH_TIME = 2.0


@dataclass(frozen=True)
class Result:
    exit_code: int
    stdout: str
    stderr: str


def run(args: list[str]) -> Result:
    """Runs a program and captures both of its outputs."""
    with _starting(args):
        # In another session, a Ctrl+C meant for the editor or a shell does not reach it.
        completed = subprocess.run(
            args,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            encoding="utf-8",
            errors="replace",
            start_new_session=True,
        )
    return Result(completed.returncode, completed.stdout, completed.stderr)


def run_to_end(args: list[str]) -> Result:
    """Like `run`, but Ctrl+C does not cut the program short: it waits, then propagates it."""
    with _starting(args):
        # In another session, the terminal does not send it the signal.
        process = subprocess.Popen(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding="utf-8",
            errors="replace",
            start_new_session=True,
        )

    with process:
        try:
            stdout, stderr = process.communicate()
        except KeyboardInterrupt:
            _wait_or_kill(process)
            raise
    return Result(process.returncode, stdout, stderr)


def stream(args: list[str], on_line: Callable[[str], None]) -> int:
    """Runs a program and delivers each line as soon as it comes out, stderr included."""
    with _starting(args):
        # In another session, as in `run`.
        process = subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            errors="replace",
            start_new_session=True,
        )

    with process:
        try:
            for line in process.stdout:
                on_line(line.rstrip("\n"))
            return process.wait()
        except BaseException:
            # Ctrl+C, or on_line failed: the process does not know it has to stop.
            process.terminate()
            _wait_or_kill(process)
            raise


def interactive(args: list[str]) -> int:
    """Runs a program that uses the user's terminal directly.

    On Ctrl+C it gets the signal too: this waits for it to finish and then propagates it.
    """
    with _starting(args):
        process = subprocess.Popen(args)

    # It is never killed: if it runs under sudo, the system does not allow it.
    interrupted = False
    while True:
        try:
            exit_code = process.wait()
            break
        except KeyboardInterrupt:
            interrupted = True
    if interrupted:
        raise KeyboardInterrupt
    return exit_code


def launch(args: list[str]) -> int | None:
    """Starts a program with its own window, which stays open even after hdock ends.

    Returns its exit code or, if it goes on after `LAUNCH_TIME`, None.
    """
    with _starting(args):
        # On its own: neither the output nor the signals of the terminal reach it.
        process = subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    try:
        return process.wait(timeout=LAUNCH_TIME)
    except subprocess.TimeoutExpired:
        return None


def _wait_or_kill(process: subprocess.Popen[str]) -> None:
    try:
        # communicate drains the output: with a full pipe, the process would never finish.
        process.communicate(timeout=STOP_TIMEOUT)
    except (subprocess.TimeoutExpired, KeyboardInterrupt):
        process.kill()
        process.wait()


@contextmanager
def _starting(args: list[str]) -> Iterator[None]:
    """Raises `HostError` if the program is not installed or cannot be run."""
    try:
        yield
    except (FileNotFoundError, PermissionError) as error:
        raise HostError(
            "Cannot run the program: {}. Check the host with: {} setup".format(args[0], APP_NAME)
        ) from error
