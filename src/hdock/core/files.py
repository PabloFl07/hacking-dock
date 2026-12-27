"""What there is in the workspace of an engagement, read without following any link.

The paths of its folders are relative to the workspace.
"""

import os
import stat
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path, PurePath

from hdock.core import clock, confined, inventory
from hdock.core.errors import HdockError

ROOT = PurePath()
# A workspace with no more items than these is read whole.
WHOLE = 200
# Items that are read of each folder. The rest are only counted.
MAX_ITEMS = 1000


class Kind(StrEnum):
    FOLDER = "folder"
    FILE = "file"
    LINK = "link"
    # A pipe, a socket...
    SPECIAL = "special"
    # It has a name, but its folder does not allow knowing anything else.
    UNREADABLE = "unreadable"


@dataclass(frozen=True)
class Item:
    """`idle` is the time since it was changed, and `target`, where a link points to."""

    name: str
    kind: Kind
    size: int = 0
    idle: timedelta = timedelta()
    target: str = ""


@dataclass(frozen=True)
class Folder:
    """`left_out` is how many items it has besides those. `problem`, why it cannot be read."""

    items: tuple[Item, ...] = ()
    left_out: int = 0
    problem: str | None = None


def read_tree(engagement_id: str) -> dict[PurePath, Folder]:
    """All the folders of a small workspace. Of one with more than `WHOLE` items, only the first."""
    workspace = inventory.workspace_path(engagement_id)
    now = clock.now()
    found = {}
    pending = [ROOT]
    count = 0
    while pending:
        path = pending.pop()
        folder = _read(workspace, path, now)
        found[path] = folder
        count += len(folder.items) + folder.left_out
        if count > WHOLE:
            return {ROOT: found[ROOT]}
        pending.extend(path / item.name for item in folder.items if item.kind == Kind.FOLDER)
    return found


def read(engagement_id: str, folders: Iterable[PurePath]) -> dict[PurePath, Folder]:
    """Only those folders, without the ones inside them."""
    workspace = inventory.workspace_path(engagement_id)
    now = clock.now()
    return {path: _read(workspace, path, now) for path in folders}


def folder_path(engagement_id: str, folder: PurePath) -> Path:
    """Where it is on the host, to give it to another program.

    Raises `HdockError` if it is gone, or the container has changed it for a link.
    """
    workspace = inventory.workspace_path(engagement_id)
    confined.check_directory(workspace, str(folder))
    return workspace / folder


def _read(workspace: Path, path: PurePath, now: datetime) -> Folder:
    try:
        with confined.open_directory(workspace, path) as directory:
            with os.scandir(directory) as entries:
                names = [entry.name for entry in entries]
            names.sort(key=lambda name: (name.casefold(), name))
            items = [_item(directory, name, now) for name in names[:MAX_ITEMS]]
    except OSError as error:
        return Folder(problem=error.strerror)
    except HdockError as error:
        return Folder(problem=str(error))
    there = tuple(item for item in items if item is not None)
    return Folder(there, max(0, len(names) - MAX_ITEMS))


def _item(directory: int, name: str, now: datetime) -> Item | None:
    """None if it has been deleted in the meantime."""
    target = ""
    try:
        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
        kind = _kind(info.st_mode)
        if kind == Kind.LINK:
            target = os.readlink(name, dir_fd=directory)
    except FileNotFoundError:
        return None
    except OSError:
        return Item(name, Kind.UNREADABLE)
    # The container can give a file any date, even one that Python cannot represent.
    present = now.timestamp()
    changed = min(max(0.0, info.st_mtime), present)
    return Item(name, kind, info.st_size, timedelta(seconds=present - changed), target)


def _kind(mode: int) -> Kind:
    if stat.S_ISDIR(mode):
        return Kind.FOLDER
    if stat.S_ISREG(mode):
        return Kind.FILE
    if stat.S_ISLNK(mode):
        return Kind.LINK
    return Kind.SPECIAL
