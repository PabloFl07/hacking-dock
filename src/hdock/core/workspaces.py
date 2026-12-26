"""Workspaces as directories: list them, archive them to a zip and delete them.

It never follows a symbolic link: it could lead outside the workspace.
"""

import hashlib
import os
import secrets
import shlex
import shutil
import stat
import zipfile
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path, PurePath

from hdock.constants import APP_NAME
from hdock.core import documents, engagements, journal, paths
from hdock.core.engagements import EngagementStatus, State
from hdock.core.errors import HdockError, JournalError

_CHUNK = 1024 * 1024


@dataclass(frozen=True)
class Workspace:
    """`age` is None if its creation time cannot be read. `idle` counts from the last change."""

    id: str
    path: Path
    state: State
    age: timedelta | None
    idle: timedelta
    files: int
    size: int

    @property
    def has_container(self) -> bool:
        return self.state != State.NO_CONTAINER


@dataclass(frozen=True)
class Archive:
    """`skipped` is what a zip cannot hold, such as sockets.

    `renamed` is how the names that are not UTF-8 are written in the zip. Both are safe to show.
    """

    path: Path
    sha256: str
    skipped: tuple[str, ...]
    renamed: tuple[str, ...] = ()


def list_all() -> list[Workspace]:
    """All workspaces, oldest first. Makes a single call to Podman."""
    found = [
        describe(status) for status in engagements.list_all() if status.state != State.NO_WORKSPACE
    ]
    return sorted(found, key=_seniority, reverse=True)


def check_deletable(engagement_id: str) -> Workspace | None:
    """The data that would be lost by deleting the engagement. None if it only has a container.

    Raises `HdockError` with the reason if it cannot be deleted.
    """
    status = engagements.get_status(engagement_id)
    if status.state == State.NO_WORKSPACE and not status.foreign:
        return None
    if status.foreign or status.mismatched:
        raise HdockError(
            "{}\nNothing was deleted. To delete only the container: {} rm {}".format(
                status.warning, APP_NAME, engagement_id
            )
        )
    workspace = _open(status)
    _check_access(workspace.path)
    return workspace


def delete(engagement_id: str) -> None:
    """Deletes the engagement: its container, if any, and then its workspace.

    It does not ask: the caller already has the user's confirmation, with the name typed.
    """
    found = check_deletable(engagement_id)
    if found is None:
        raise HdockError("{} no longer has a workspace.".format(engagement_id))
    workspace = found.path
    try:
        _record("delete", "ok", engagement_id, {})
    except JournalError as error:
        raise JournalError(
            "Nothing was deleted, because there would be no record of it.\n" + str(error)
        ) from error
    try:
        engagements.discard_container(engagement_id)
    except HdockError as error:
        _record("delete", "error", engagement_id, {"error": str(error)})
        raise HdockError(
            "The container could not be deleted, so the data was not touched.\n" + str(error)
        ) from error
    # Under another name, stopping halfway does not leave a broken workspace that looks fine.
    condemned = workspace.with_name(".delete-{}-{}".format(engagement_id, secrets.token_hex(4)))
    remaining = workspace
    try:
        workspace.rename(condemned)
        remaining = condemned
        shutil.rmtree(condemned)
    except OSError as error:
        message = "It could not be fully deleted. The directory {} remains: {}".format(
            remaining, error.strerror
        )
        if found.has_container:
            message += "\nThe container was deleted."
        _record("delete", "error", engagement_id, {"error": message})
        raise HdockError(message) from error


def archive(engagement_id: str, destination: Path | None = None) -> Archive:
    """Saves the workspace to an unencrypted zip and checks its contents.

    If anything fails, no zip is left behind. The workspace never changes.
    """
    workspace = _open(engagements.get_status(engagement_id))
    if workspace.state == State.RUNNING:
        raise HdockError(
            "{0} is running and its files could change. Stop it first with: {1} stop {0}".format(
                engagement_id, APP_NAME
            )
        )
    _check_access(workspace.path)
    directory = _destination(destination, workspace.path)
    target = _free_name(directory, engagement_id)
    partial = target.with_name(".{}.{}.partial".format(target.name, secrets.token_hex(4)))
    try:
        expected, skipped, renamed = _write_zip(workspace.path, partial)
        _verify_zip(partial, expected)
        with partial.open("rb") as file:
            digest = hashlib.file_digest(file, "sha256").hexdigest()
        partial.rename(target)
    except (OSError, ValueError, zipfile.BadZipFile) as error:
        raise HdockError(
            "Could not archive {} to {}: {}. The workspace has not changed.".format(
                engagement_id, directory, error
            )
        ) from error
    finally:
        partial.unlink(missing_ok=True)
    try:
        _record("archive", "ok", engagement_id, {"path": str(target), "sha256": digest})
    except JournalError as error:
        raise JournalError(
            "The archive {} was created, but there is no record of it.\n{}".format(target, error)
        ) from error
    return Archive(target, digest, skipped, renamed)


def _seniority(workspace: Workspace) -> timedelta:
    if workspace.age is None:
        return workspace.idle
    return workspace.age


def _open(status: EngagementStatus) -> Workspace:
    """The workspace of an engagement. Raises `HdockError` if it has none or it is a link."""
    path = paths.workspace_dir(status.id)
    if status.state == State.NO_WORKSPACE:
        raise HdockError(status.warning)
    if path.is_symlink():
        raise HdockError("{} is a link to another directory, so it is left alone.".format(path))
    return describe(status)


def describe(status: EngagementStatus) -> Workspace:
    """Measures the workspace of an engagement that has one. Goes through all its files."""
    path = paths.workspace_dir(status.id)
    now = _now()
    age = None
    if status.created_at is not None:
        age = now - status.created_at
    files = 0
    size = 0
    changed = 0.0
    for _, info in _walk(path):
        if not stat.S_ISDIR(info.st_mode):
            files += 1
            size += info.st_size
            changed = max(changed, info.st_mtime)
    if files == 0:
        changed = path.lstat().st_mtime
    idle = now - datetime.fromtimestamp(changed).astimezone()
    return Workspace(status.id, path, status.state, age, idle, files, size)


def _walk(directory: Path) -> list[tuple[Path, os.stat_result]]:
    """Everything it contains, in order and without following links. Skips unreadable items."""
    found = []
    for parent, names, files in directory.walk():
        # Unsorted, the zip would change from one time to the next.
        names.sort()
        for name in sorted([*names, *files]):
            path = parent / name
            try:
                found.append((path, path.lstat()))
            except OSError:
                # With the container running, it may have been deleted in the meantime.
                continue
    return found


def _check_access(workspace: Path) -> None:
    """Checks that the user can read and delete everything, before starting."""
    foreign = False
    locked = False
    for _, info in [(workspace, workspace.lstat()), *_walk(workspace)]:
        needed = 0
        if stat.S_ISDIR(info.st_mode):
            needed = stat.S_IRWXU
        elif stat.S_ISREG(info.st_mode):
            needed = stat.S_IRUSR
        if info.st_uid != os.getuid():
            foreign = True
        elif info.st_mode & needed != needed:
            locked = True
    commands = []
    if foreign:
        commands.append(["podman", "unshare", "chown", "-R", "0:0", str(workspace)])
    if foreign or locked:
        commands.append(["chmod", "-R", "u+rwX", str(workspace)])
    if commands:
        raise HdockError(
            "In {} there are files your user cannot read or delete: a program in the "
            "container left them that way. Nothing was changed. To fix it:\n{}".format(
                workspace, "\n".join("  " + shlex.join(command) for command in commands)
            )
        )


def _destination(destination: Path | None, workspace: Path) -> Path:
    if destination is None:
        destination = paths.archive_dir()
    if destination is None:
        raise HdockError(
            "Your Downloads directory is unknown. Choose a directory with --dest, or with "
            "archive_dir in {}".format(paths.config_file())
        )
    directory = destination.expanduser().absolute()
    if not directory.is_dir():
        raise HdockError("The destination directory does not exist: {}".format(directory))
    if directory.resolve().is_relative_to(workspace.resolve()):
        raise HdockError("The destination cannot be inside the workspace itself.")
    return directory


def _free_name(directory: Path, engagement_id: str) -> Path:
    first = "{}-{}".format(engagement_id, _now().strftime("%Y%m%dT%H%M%S"))
    target = directory / (first + ".zip")
    number = 2
    while target.exists() or target.is_symlink():
        target = directory / "{}.{}.zip".format(first, number)
        number += 1
    return target


class _ZipNames:
    """The name in the zip of each item of a workspace.

    A name that is not UTF-8 does not fit in a zip: its strange bytes are written as `\\xe9`.
    """

    def __init__(self, workspace: Path, items: list[tuple[Path, os.stat_result]]) -> None:
        self._names = {workspace: workspace.name}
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


def _write_zip(
    workspace: Path, file: Path
) -> tuple[dict[str, str], tuple[str, ...], tuple[str, ...]]:
    """Writes the zip. Returns the sha256 of each entry, what was not saved and what was renamed."""
    digests = {}
    skipped = []
    items = _walk(workspace)
    names = _ZipNames(workspace, items)
    descriptor = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as output:
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as target:
            for path, info in [(workspace, workspace.lstat()), *items]:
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
    return digests, _printable(skipped), _printable(renamed)


def _printable(names: list[str]) -> tuple[str, ...]:
    return tuple(documents.printable(name) for name in names)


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
    entry.create_system = 3
    entry.external_attr = info.st_mode << 16
    target.writestr(entry, content)
    return hashlib.sha256(content).hexdigest()


def _verify_zip(file: Path, expected: dict[str, str]) -> None:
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


def _record(action: str, result: str, engagement_id: str, detail: dict[str, str]) -> None:
    file = paths.workspaces_log()
    try:
        paths.make_private_dir(file.parent)
    except HdockError as error:
        raise JournalError(str(error)) from error
    journal.record_workspace(file, action, result, engagement_id, detail)


def _now() -> datetime:
    """Local time with its time zone."""
    return datetime.now().astimezone()
