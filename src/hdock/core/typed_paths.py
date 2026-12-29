"""Paths typed by the user when there is no shell in between to complete them or remove quotes."""

import shlex
from pathlib import Path

from hdock.core import paths
from hdock.core.errors import HdockError
from hdock.core.safe_text import is_showable


def parse(text: str) -> Path:
    """The path in that text, which can be written as in a shell.

    Dragging a file to a terminal leaves its path between quotes, or with its spaces escaped. If
    there is a file with that very text as its name, that one is meant.
    """
    path = Path(text)
    try:
        if paths.is_file(paths.user_file(path)):
            return path
        words = shlex.split(text)
    except (HdockError, ValueError):
        return path
    # With several, the spaces were not escaped: they are part of the name.
    if len(words) != 1 or not words[0]:
        return path
    return Path(words[0])


def completions(text: str) -> list[str]:
    """The ways in which a path can go on, one level further. Directories end in `/`.

    They are written as they are, without quotes. Hidden files need their dot.
    """
    parent, slash, start = text.rpartition("/")
    parent += slash
    found = []
    try:
        for path in paths.user_file(Path(parent)).iterdir():
            name = path.name
            hidden = name.startswith(".") and not start.startswith(".")
            if hidden or not name.startswith(start) or not _fits_in_a_line(name):
                continue
            if path.is_dir():
                name += "/"
            found.append(parent + name)
    # It may not exist yet, or not be readable. There is nothing to suggest, and that is all.
    except (HdockError, OSError):
        return []
    return sorted(found)


def _fits_in_a_line(name: str) -> bool:
    return is_showable(name) and "\n" not in name and "\t" not in name
