"""Files below a workspace, reached without following links, not even in the directories.

The container can write there as root: a `logs/` changed for a link would take hdock out of the
workspace.
"""

import errno
import os
import secrets
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path, PurePath

from hdock.core.errors import HdockError

_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
# Opening a pipe would block without O_NONBLOCK.
_REGULAR = os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC


class NotRegularError(OSError):
    """There is something, but it is not a file: a directory, a pipe..."""


def append(workspace: Path, name: str, content: bytes) -> None:
    """Adds to a file in one go, creating it if it is missing. Its directory has to exist."""
    path = PurePath(name)
    with (
        _errors(workspace / path),
        open_directory(workspace, path.parent) as directory,
        open_regular(path.name, os.O_WRONLY | os.O_APPEND | os.O_CREAT, directory) as descriptor,
    ):
        _write(descriptor, content)


def replace(workspace: Path, name: str, content: bytes) -> None:
    """Writes a whole file, over whatever has its name. Creates its directory if missing."""
    path = PurePath(name)
    temporary = ".{}.{}".format(path.name, secrets.token_hex(4))
    with (
        _errors(workspace / path),
        open_directory(workspace, path.parent, create=True) as directory,
    ):
        try:
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            with open_regular(temporary, flags, directory) as descriptor:
                _write(descriptor, content)
            os.replace(temporary, path.name, src_dir_fd=directory, dst_dir_fd=directory)
        except BaseException:
            _remove(directory, temporary)
            raise


def read(workspace: Path, name: str, max_size: int) -> bytes | None:
    """The contents of a file. None if it is missing, or its directory is."""
    path = PurePath(name)
    with _errors(workspace / path):
        try:
            with (
                open_directory(workspace, path.parent) as directory,
                open_regular(path.name, os.O_RDONLY, directory) as descriptor,
            ):
                content = read_up_to(descriptor, max_size)
        except FileNotFoundError:
            return None
    if content is None:
        raise HdockError("{} is too large".format(workspace / path))
    return content


def exists(workspace: Path, name: str) -> bool:
    """Whether there is anything with that name, even a link. Its directory has to exist."""
    path = PurePath(name)
    with _errors(workspace / path), open_directory(workspace, path.parent) as directory:
        try:
            os.stat(path.name, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            return False
    return True


def check_directory(workspace: Path, name: str) -> None:
    """Raises `HdockError` if it is not a directory, or there is a link on the way."""
    path = PurePath(name)
    with _errors(workspace / path), open_directory(workspace, path):
        return


def make_directory(workspace: Path, name: str) -> bool:
    """Creates a directory if it is missing, and returns whether it was.

    Raises `HdockError` if there is something else with its name.
    """
    path = PurePath(name)
    with _errors(workspace / path):
        with open_directory(workspace, path.parent) as directory:
            created = _make_directory(directory, path.name)
        with open_directory(workspace, path):
            return created


@contextmanager
def open_directory(workspace: Path, path: PurePath, create: bool = False) -> Iterator[int]:
    """The descriptor of a directory. Goes down one at a time, so as not to follow any link.

    Raises `HdockError` if there is one on the way, and `OSError` for the rest. With `create`, the
    last one can be missing.
    """
    # The workspace itself can be behind a link of the user's.
    descriptor = os.open(workspace, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    walked = workspace
    try:
        for position, part in enumerate(path.parts, start=1):
            walked = walked / part
            if create and position == len(path.parts):
                _make_directory(descriptor, part)
            try:
                following = os.open(part, _DIRECTORY, dir_fd=descriptor)
            except NotADirectoryError as error:
                raise HdockError("{} is a link, or is not a directory".format(walked)) from error
            os.close(descriptor)
            descriptor = following
        yield descriptor
    finally:
        os.close(descriptor)


@contextmanager
def open_regular(name: str | Path, flags: int, directory: int | None = None) -> Iterator[int]:
    """The descriptor of a file. Raises `OSError` if it is a link, or not a regular file.

    `directory` is the descriptor of the one it is in. Without it, `name` is a whole path.
    """
    descriptor = os.open(name, flags | _REGULAR, 0o666, dir_fd=directory)
    try:
        # Checked once open: the container could change the file in between.
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise NotRegularError(errno.EINVAL, "it is not a regular file")
        yield descriptor
    finally:
        os.close(descriptor)


def read_up_to(descriptor: int, max_size: int) -> bytes | None:
    """All of an open file. None if it is larger than that."""
    with os.fdopen(descriptor, "rb", closefd=False) as source:
        content = source.read(max_size + 1)
    if len(content) > max_size:
        return None
    return content


@contextmanager
def _errors(file: Path) -> Iterator[None]:
    try:
        yield
    except OSError as error:
        reason = error.strerror
        if error.errno == errno.ELOOP:
            reason = "it is a link, not a regular file"
        raise HdockError("{}: {}".format(file, reason)) from error


def _make_directory(parent: int, name: str) -> bool:
    try:
        os.mkdir(name, 0o700, dir_fd=parent)
    except FileExistsError:
        return False
    return True


def _write(descriptor: int, content: bytes) -> None:
    # A single operation, except if the disk fills up halfway.
    while content:
        content = content[os.write(descriptor, content) :]


def _remove(directory: int, name: str) -> None:
    try:
        os.unlink(name, dir_fd=directory)
    except FileNotFoundError:
        return
