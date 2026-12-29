"""Workspaces as directories: list them, archive them to a zip and delete them.

It never follows a symbolic link: it could lead outside the workspace.
"""

import hashlib
import os
import re
import secrets
import shlex
import shutil
import stat
import zipfile
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from hdock.constants import APP_NAME
from hdock.core import clock, engagements, inventory, journal, paths, zips
from hdock.core.errors import HdockError, JournalError
from hdock.core.inventory import EngagementStatus, State

# Something changed more recently may belong to an operation that is still under way.
_LEFTOVER_AGE = timedelta(minutes=10)
_CONDEMNED = re.compile(r"\.delete-(.+)-[0-9a-f]{8}")
_TEMPORARY = re.compile(r"\.create-[a-z0-9_]{8}")
_PARTIAL = re.compile(r"\..+\.zip\.[0-9a-f]{8}\.partial")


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
    """`skipped` and `renamed` are those of `zips.Written`."""

    path: Path
    sha256: str
    skipped: tuple[str, ...]
    renamed: tuple[str, ...] = ()


@dataclass(frozen=True)
class Leftover:
    """What an operation that was cut short left behind. It may hold data of a client.

    `origin` is the operation: `creation`, `deletion` or `archive`. `age` counts from its last
    change.
    """

    path: Path
    origin: str
    size: int
    age: timedelta


def list_all() -> list[Workspace]:
    """All workspaces, oldest first. Makes a single call to Podman."""
    found = [
        describe(status) for status in inventory.list_all() if status.state != State.NO_WORKSPACE
    ]
    return sorted(found, key=_seniority, reverse=True)


def check_deletable(engagement_id: str) -> Workspace | None:
    """The data that would be lost by deleting the engagement. None if it only has a container.

    Raises `HdockError` with the reason if it cannot be deleted.
    """
    status = inventory.get_status(engagement_id)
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
        _record("delete", "started", engagement_id, {})
    except JournalError as error:
        raise JournalError(
            "Nothing was deleted, because there would be no record of it.\n" + str(error)
        ) from error
    try:
        engagements.discard_container(engagement_id)
    except HdockError as error:
        message = "The container could not be deleted, so the data was not touched.\n" + str(error)
        raise HdockError(_with_record("delete", engagement_id, message)) from error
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
        raise HdockError(_with_record("delete", engagement_id, message)) from error
    _record_deleted(engagement_id, {})


def leftovers() -> list[Leftover]:
    """What interrupted operations left behind, sorted by path. Links are not followed.

    Without what has just changed: it may belong to an operation under way, of another hdock.
    """
    found = []
    for path, origin in _possible_leftovers():
        try:
            leftover = _measure_leftover(path, origin)
        except OSError:
            # It is no longer there: most of the archives that were started have ended.
            continue
        if leftover is not None and leftover.age >= _LEFTOVER_AGE:
            found.append(leftover)
    return sorted(found, key=lambda leftover: leftover.path)


def delete_leftover(leftover: Leftover) -> None:
    """Deletes it, and records the end of the deletion that was interrupted, if it was one.

    It does not ask: the caller already has the user's confirmation.
    """
    path = leftover.path
    if path not in [found.path for found in leftovers()]:
        raise HdockError("{} has changed, so it was not deleted.".format(path))
    try:
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink()
    except OSError as error:
        raise HdockError("Cannot delete {}: {}".format(path, error.strerror)) from error
    condemned = _CONDEMNED.fullmatch(path.name)
    if condemned is not None:
        _record_deleted(condemned[1], {"leftover": str(path)})


def _possible_leftovers() -> list[tuple[Path, str]]:
    """Only by their name. Archives can be anywhere, so the log says where they were."""
    found = {}
    try:
        for path in paths.load_settings().workspaces_dir.iterdir():
            if _CONDEMNED.fullmatch(path.name):
                found[path] = "deletion"
            elif _TEMPORARY.fullmatch(path.name):
                found[path] = "creation"
    except OSError:
        # Before the first engagement there is no directory. The rest of hdock says the others.
        pass
    try:
        entries = journal.workspace_entries(paths.workspaces_log())
    except JournalError:
        # Archiving and deleting do say it, because they need the log.
        entries = []
    for entry in entries:
        detail = entry.get("detail")
        if entry.get("result") != "started" or not isinstance(detail, dict):
            continue
        partial = detail.get("partial")
        if isinstance(partial, str) and _PARTIAL.fullmatch(Path(partial).name):
            found[Path(partial)] = "archive"
    return list(found.items())


def _measure_leftover(path: Path, origin: str) -> Leftover | None:
    """None if it is not what hdock leaves, such as a link."""
    info = path.lstat()
    items = [info]
    if origin == "archive":
        if not stat.S_ISREG(info.st_mode):
            return None
    elif not stat.S_ISDIR(info.st_mode):
        return None
    else:
        items.extend(item for _, item in _walk(path))
    size = sum(item.st_size for item in items if not stat.S_ISDIR(item.st_mode))
    # The second one also changes on renaming it, which is the first step of a deletion.
    changed = max(max(item.st_mtime, item.st_ctime) for item in items)
    return Leftover(path, origin, size, clock.now() - datetime.fromtimestamp(changed).astimezone())


def archive(engagement_id: str, destination: Path | None = None) -> Archive:
    """Saves the workspace to an unencrypted zip and checks its contents.

    If anything fails, no zip is left behind. The workspace never changes.
    """
    workspace = _open(inventory.get_status(engagement_id))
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
        _record("archive", "started", engagement_id, {"partial": str(partial)})
    except JournalError as error:
        raise JournalError(
            "Nothing was archived, because there would be no record of it.\n" + str(error)
        ) from error
    try:
        written = zips.write(workspace.path, _walk(workspace.path), partial)
        zips.verify(partial, written.digests)
        with partial.open("rb") as file:
            digest = hashlib.file_digest(file, "sha256").hexdigest()
        partial.rename(target)
    except (OSError, ValueError, zipfile.BadZipFile) as error:
        message = "Could not archive {} to {}: {}. The workspace has not changed.".format(
            engagement_id, directory, error
        )
        raise HdockError(_with_record("archive", engagement_id, message)) from error
    except KeyboardInterrupt:
        _with_record("archive", engagement_id, "Interrupted with Ctrl+C.")
        raise
    finally:
        partial.unlink(missing_ok=True)
    try:
        _record("archive", "ok", engagement_id, {"path": str(target), "sha256": digest})
    except JournalError as error:
        raise JournalError(
            "The archive {} was created, but there is no record of it.\n{}".format(target, error)
        ) from error
    return Archive(target, digest, written.skipped, written.renamed)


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
    now = clock.now()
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
    first = "{}-{}".format(engagement_id, clock.now().strftime("%Y%m%dT%H%M%S"))
    target = directory / (first + ".zip")
    number = 2
    while target.exists() or target.is_symlink():
        target = directory / "{}.{}.zip".format(first, number)
        number += 1
    return target


def _record_deleted(engagement_id: str, detail: dict[str, str]) -> None:
    try:
        _record("delete", "ok", engagement_id, detail)
    except JournalError as error:
        raise JournalError(
            "The data of {} was deleted, but its end was not logged.\n{}".format(
                engagement_id, error
            )
        ) from error


def _with_record(action: str, engagement_id: str, failure: str) -> str:
    """Records a failure and returns it, with a note if it could not be recorded."""
    try:
        _record(action, "error", engagement_id, {"error": failure})
    except JournalError as error:
        return "{}\nIn addition, the failure was not logged: {}".format(failure, error)
    return failure


def _record(action: str, result: str, engagement_id: str, detail: dict[str, str]) -> None:
    file = paths.workspaces_log()
    try:
        paths.make_private_dir(file.parent)
    except HdockError as error:
        raise JournalError(str(error)) from error
    journal.record_workspace(file, action, result, engagement_id, detail)
