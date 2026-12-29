"""Editing a file of a workspace on a private copy, which only replaces it once it is right."""

import os
import shutil
import signal
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import FrameType

from hdock.constants import APP_NAME
from hdock.core import documents, paths
from hdock.core.errors import HdockError

# Closing the window of the terminal, and being asked to end. By default, Python just dies.
_ENDINGS = (signal.SIGHUP, signal.SIGTERM)


@contextmanager
def private_copy(name: str, content: bytes) -> Iterator[Path]:
    """In memory, and out of reach of the container. It is deleted on leaving, whatever happens.

    Only from the main thread, which is the one that receives the signals.
    """
    with (
        TemporaryDirectory(prefix=APP_NAME + "-", dir=paths.runtime_dir()) as directory,
        _deleted_if_ended(directory),
    ):
        copy = Path(directory) / name
        documents.write_bytes(copy, content)
        yield copy


@contextmanager
def _deleted_if_ended(directory: str) -> Iterator[None]:
    """Deletes it if a signal ends the program, which then ends as it would have."""
    previous = {ending: signal.getsignal(ending) for ending in _ENDINGS}

    def end(number: int, frame: FrameType | None) -> None:
        # The editor receives it too, and may be deleting its own files there.
        shutil.rmtree(directory, ignore_errors=True)
        signal.signal(number, previous[number])
        os.kill(os.getpid(), number)

    # Whoever ignores one, such as `nohup`, wants to go on.
    changed = [ending for ending in _ENDINGS if previous[ending] != signal.SIG_IGN]
    try:
        for ending in changed:
            signal.signal(ending, end)
        yield
    finally:
        for ending in changed:
            signal.signal(ending, previous[ending])


def check_untouched(file: Path, original: bytes) -> None:
    """Raises `HdockError` if the file is no longer what it was when the edition began."""
    try:
        now = documents.read_bytes(file)
    except HdockError:
        now = None
    if now != original:
        raise HdockError("{} was changed meanwhile, so nothing was saved.".format(file))
