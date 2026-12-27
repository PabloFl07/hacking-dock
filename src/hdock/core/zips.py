"""A directory in a zip: writes it, and checks that the zip holds exactly the same.

A link is stored as a link, never as what it points to.
"""

import hashlib
import os
import stat
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePath

from hdock.core.safe_text import printable

_CHUNK = 1024 * 1024
_UNIX = 3

# Each path with its `lstat`, without the directory that contains them all.
Items = list[tuple[Path, os.stat_result]]


@dataclass(frozen=True)
class Written:
    """`digests` is the SHA-256 of each entry.

    `skipped` is what a zip cannot hold, such as sockets, and `renamed` how the names that are
    not UTF-8 are written in it. Both are safe to show.
    """

    digests: dict[str, str]
    skipped: tuple[str, ...]
    renamed: tuple[str, ...]


def write(directory: Path, items: Items, file: Path) -> Written:
    """Writes `directory` and its `items` to a new file, which only the user can read."""
    digests = {}
    skipped = []
    names = _Names(directory, items)
    descriptor = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as output:
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as target:
            for path, info in [(directory, directory.lstat()), *items]:
                name = names.of(path)
                if stat.S_ISLNK(info.st_mode):
                    digests[name] = _add_link(target, path, name, info)
                elif stat.S_ISDIR(info.st_mode):
                    entry = zipfile.ZipInfo.from_file(path, name, strict_timestamps=False)
                    target.writestr(entry, b"")
                    digests[entry.filename] = hashlib.sha256(b"").hexdigest()
                elif stat.S_ISREG(info.st_mode):
                    digests[name] = _add_file(target, path, name)
                else:
                    skipped.append(name)
        # The original may be deleted afterwards: this has to be on disk by then.
        output.flush()
        os.fsync(output.fileno())
    renamed = [name for name in names.renamed if name not in skipped]
    return Written(digests, _printable(skipped), _printable(renamed))


def verify(file: Path, expected: dict[str, str]) -> None:
    """Raises `ValueError` if the zip does not contain exactly what was read."""
    found = {}
    with zipfile.ZipFile(file) as source:
        for name in source.namelist():
            digest = hashlib.sha256()
            with source.open(name) as content:
                while chunk := content.read(_CHUNK):
                    digest.update(chunk)
            found[name] = digest.hexdigest()
    if found != expected:
        raise ValueError("the contents of the zip do not match the original")


class _Names:
    """The name in the zip of each item of a directory.

    A name that is not UTF-8 does not fit in a zip: its strange bytes are written as `\\xe9`.
    """

    def __init__(self, directory: Path, items: Items) -> None:
        self._names = {directory: directory.name}
        # Each directory with the names in use, so as not to repeat one.
        self._used = {}
        for path, _ in items:
            self._used.setdefault(path.parent, set()).add(path.name)
        self.renamed = []

    def of(self, path: Path) -> str:
        if path not in self._names:
            name = _legible(path.name)
            if name != path.name:
                name = self._free(path.parent, name)
            self._names[path] = self.of(path.parent) + "/" + name
            if name != path.name:
                self.renamed.append(self._names[path])
        return self._names[path]

    def _free(self, parent: Path, name: str) -> str:
        used = self._used.setdefault(parent, set())
        free = PurePath(name)
        number = 2
        while free.name in used:
            free = PurePath(name).with_stem("{}.{}".format(PurePath(name).stem, number))
            number += 1
        used.add(free.name)
        return free.name


def _legible(name: str) -> str:
    # Python keeps the bytes that are not UTF-8 as half characters.
    return os.fsencode(name).decode("utf-8", errors="backslashreplace")


def _printable(names: list[str]) -> tuple[str, ...]:
    return tuple(printable(name) for name in names)


def _add_file(target: zipfile.ZipFile, path: Path, name: str) -> str:
    entry = zipfile.ZipInfo.from_file(path, name, strict_timestamps=False)
    entry.compress_type = zipfile.ZIP_DEFLATED
    digest = hashlib.sha256()
    with path.open("rb") as source, target.open(entry, "w", force_zip64=True) as copy:
        while chunk := source.read(_CHUNK):
            digest.update(chunk)
            copy.write(chunk)
    return digest.hexdigest()


def _add_link(target: zipfile.ZipFile, path: Path, name: str, info: os.stat_result) -> str:
    """Saves the link, not what it points to."""
    content = os.fsencode(path.readlink())
    entry = zipfile.ZipInfo(name)
    entry.create_system = _UNIX
    entry.external_attr = info.st_mode << 16
    target.writestr(entry, content)
    return hashlib.sha256(content).hexdigest()
