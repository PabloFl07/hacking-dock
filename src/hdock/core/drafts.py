"""Editing a file of a workspace on a private copy, which only replaces it once it is right."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from hdock.constants import APP_NAME
from hdock.core import documents, paths
from hdock.core.errors import HdockError


@contextmanager
def private_copy(name: str, content: bytes) -> Iterator[Path]:
    """In memory, and out of reach of the container. It is deleted on leaving, whatever happens."""
    with TemporaryDirectory(prefix=APP_NAME + "-", dir=paths.runtime_dir()) as directory:
        copy = Path(directory) / name
        documents.write_bytes(copy, content)
        yield copy


def check_untouched(file: Path, original: bytes) -> None:
    """Raises `HdockError` if the file is no longer what it was when the edition began."""
    try:
        now = documents.read_bytes(file)
    except HdockError:
        now = None
    if now != original:
        raise HdockError("{} was changed meanwhile, so nothing was saved.".format(file))
