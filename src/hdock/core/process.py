"""Runs external programs. It is the only module that imports `subprocess`.

A non-zero exit code is not an error here: the caller interprets it.
"""

import subprocess
from collections.abc import Callable
from dataclasses import dataclass

from hdock.constants import APP_NAME
from hdock.core.errors import HostError

# Seconds to wait after Ctrl+C before killing the process.
STOP_TIMEOUT = 10.0


@dataclass(frozen=True)
class Result:
    exit_code: int
    stdout: str
    stderr: str


def run(args: list[str]) -> Result:
    """Runs a program and captures both of its outputs."""
    try:
        completed = subprocess.run(
            args, capture_output=True, check=False, encoding="utf-8", errors="replace"
        )
    except (FileNotFoundError, PermissionError) as error:
        raise _not_available(args) from error
    return Result(completed.returncode, completed.stdout, completed.stderr)


def run_to_end(args: list[str]) -> Result:
    """Like `run`, but Ctrl+C does not cut the program short: it waits, then propagates it."""
    try:
        # In another session, the terminal does not send it the signal.
        process = subprocess.Popen(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding="utf-8",
            errors="replace",
            start_new_session=True,
        )
    except (FileNotFoundError, PermissionError) as error:
        raise _not_available(args) from error

    with process:
        try:
            stdout, stderr = process.communicate()
        except KeyboardInterrupt:
            _wait_or_kill(process)
            raise
    return Result(process.returncode, stdout, stderr)


def stream(args: list[str], on_line: Callable[[str], None]) -> int:
    """Runs a program and delivers each line as soon as it comes out, stderr included."""
    try:
        process = subprocess.Popen(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            errors="replace",
        )
    except (FileNotFoundError, PermissionError) as error:
        raise _not_available(args) from error

    with process:
        try:
            for line in process.stdout:
                on_line(line.rstrip("\n"))
            return process.wait()
        except KeyboardInterrupt:
            # The terminal has already sent the signal to the process too.
            _wait_or_kill(process)
            raise
        except BaseException:
            # on_line failed: the process does not know it has to stop.
            process.terminate()
            _wait_or_kill(process)
            raise


def interactive(args: list[str]) -> int:
    """Runs a program that uses the user's terminal directly.

    On Ctrl+C it gets the signal too: this waits for it to finish and then propagates it.
    """
    try:
        process = subprocess.Popen(args)
    except (FileNotFoundError, PermissionError) as error:
        raise _not_available(args) from error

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


def _wait_or_kill(process: subprocess.Popen[str]) -> None:
    try:
        # communicate drains the output: with a full pipe, the process would never finish.
        process.communicate(timeout=STOP_TIMEOUT)
    except (subprocess.TimeoutExpired, KeyboardInterrupt):
        process.kill()
        process.wait()


def _not_available(args: list[str]) -> HostError:
    return HostError(
        "Cannot run the program: {}. Check the host with: {} setup".format(args[0], APP_NAME)
    )
