"""Engagements: a workspace on the host and a Podman container for each one."""

import json
import secrets
import shutil
import stat
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from importlib import resources
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp
from typing import Any

from hdock import constants
from hdock.core import documents, images, journal, metadata, paths, podman, scope, scope_versions
from hdock.core.documents import Problem
from hdock.core.errors import HdockError, JournalError, PodmanError, UsageError
from hdock.core.images import Image
from hdock.core.metadata import AuditDetails, Engagement, Kind
from hdock.core.paths import Settings
from hdock.core.scope import Checked, Scope
from hdock.core.scope_versions import Change

_MARKER_NAME = "." + constants.APP_NAME
_MARKER_VERSION = 1
_NETWORK = "pasta"
_DEFAULT_TERMINAL = "xterm-256color"
# In order: each directory comes after the one that contains it.
_DIRECTORIES = ("notes", "notes/findings", "evidence", *journal.DIRECTORIES)
_STOPPED_STATES = frozenset({"configured", "created", "exited", "stopped"})


class State(StrEnum):
    RUNNING = "running"
    STOPPED = "stopped"
    NO_CONTAINER = "no container"
    NO_WORKSPACE = "no workspace"


@dataclass(frozen=True)
class EngagementStatus:
    """State of an engagement.

    `engagement` is None if its file cannot be read, and `created_at` if there is no workspace.
    `foreign` means there is a directory with its name, but it is not hdock's. `mismatched`
    means the container was not created for the workspace that is there now.
    """

    id: str
    state: State
    modes: tuple[str, ...]
    engagement: Engagement | None
    created_at: datetime | None
    warning: str | None
    foreign: bool = False
    mismatched: bool = False


@dataclass(frozen=True)
class ForeignDir:
    """A directory that sits among the workspaces but is not one. `reason` says why."""

    path: Path
    reason: str


@dataclass(frozen=True)
class ActionResult:
    """`changed` is False if it was already as requested."""

    changed: bool
    warning: str | None = None


@dataclass(frozen=True)
class ShellResult:
    """`running` is False if the container is no longer running when the shell ends."""

    running: bool
    warning: str | None = None


@dataclass(frozen=True)
class Validation:
    """What the files of an engagement say, and everything that is wrong in them.

    `engagement` and `scope` are None if they cannot be used. The problems prevent starting it;
    the warnings do not. `scope_content` is what was checked, None if it could not be read.
    """

    workspace: Path
    engagement: Engagement | None
    scope: Scope | None
    scope_content: bytes | None
    problems: tuple[Problem, ...]
    warnings: tuple[Problem, ...]

    @property
    def summary(self) -> str:
        """The problems, one per line, under the path of the file to edit."""
        lines = []
        file = None
        for problem in self.problems:
            if problem.file != file:
                file = problem.file
                lines.append(str(self.workspace / file))
            lines.append("  " + str(problem))
        return "\n".join(lines)


@dataclass(frozen=True)
class ScopeStatus:
    """What `scope.yaml` says. `change` is None if it is the version recorded last.

    `warning` is about recording it, not about what it says.
    """

    file: Path
    audit: bool
    checked: Checked
    change: Change | None
    warning: str | None = None


class UnrecordedScopeError(HdockError):
    """The scope is not the one recorded last, or none is, and nobody has said why."""

    def __init__(self, engagement_id: str, change: Change) -> None:
        super().__init__(
            "{1}: {2}.\n"
            "See it with:\n  {0} scope {1}\n"
            'Then record it, saying why, with:\n  {0} scope {1} --reason "…"'.format(
                constants.APP_NAME, engagement_id, change.description
            )
        )
        self.change = change


@dataclass(frozen=True)
class _Container:
    id: str
    engagement_id: str
    state: str
    modes: tuple[str, ...]
    workspace_uuid: str | None


@dataclass(frozen=True)
class _Marker:
    """Identity of a workspace. Written when it is created, and never changed."""

    uuid: str
    created_at: datetime


class _InvalidMarkerError(Exception):
    """The directory is not an hdock workspace. The message is the reason."""


@dataclass(frozen=True)
class _Found:
    """What there is of an engagement.

    Without `marker` there is no workspace: either the directory is missing, or it is foreign
    and `foreign` says why.
    """

    id: str
    path: Path
    marker: _Marker | None
    foreign: str | None
    container: _Container | None

    @property
    def matches(self) -> bool:
        """Whether the container was created for this workspace."""
        return (
            self.marker is not None
            and self.container is not None
            and self.container.workspace_uuid == self.marker.uuid
        )


def check_available(engagement_id: str) -> None:
    """Raises `HdockError` if the id is taken, to know it before asking for anything else."""
    _check_available(engagement_id, paths.workspace_dir(engagement_id))


def create(
    engagement_id: str,
    image: Image,
    description: str = "",
    audit: AuditDetails | None = None,
    scope_content: bytes | None = None,
) -> Engagement:
    """Creates the workspace and the container, stopped. If anything fails, leaves neither.

    Without `audit` it is a lab. `scope_content` comes from `scope.read_prepared`; without it,
    the scope is an empty template.
    """
    workspace = paths.workspace_dir(engagement_id)
    settings = _mountable_settings()
    _check_available(engagement_id, workspace)

    engagement = Engagement(
        id=engagement_id,
        description=description,
        created_at=_now().replace(microsecond=0),
        image_tag=image.tag,
        image_id=image.id,
        modes=image.modes,
        base_digest=image.base_digest,
        image_built_at=image.built_at,
    )
    if audit is not None:
        engagement = replace(
            engagement,
            kind=Kind.AUDIT,
            client=audit.client,
            start=audit.start,
            expected_end=audit.expected_end,
            authorization=audit.authorization,
        )
    metadata.check_texts(engagement)
    marker = _Marker(str(uuid.uuid4()), engagement.created_at)
    paths.ensure_base_dirs()
    with TemporaryDirectory(prefix=constants.APP_NAME + "-create-") as directory:
        id_file = Path(directory) / "container-id"
        temporary = _make_temporary(settings.workspaces_dir)
        try:
            digest = _fill_workspace(temporary, engagement, scope_content)
            _write_marker(temporary, engagement_id, marker)
            temporary.rename(workspace)
            _create_container(engagement, marker, workspace, settings.shared_dir, id_file)
        except OSError as error:
            _undo(temporary, workspace, id_file)
            raise HdockError(
                "Cannot create the workspace {}: {}".format(workspace, error.strerror)
            ) from error
        except BaseException:
            _undo(temporary, workspace, id_file)
            raise
    _record_done(workspace, "create", {"image": image.tag})
    _record_done(workspace, "scope", {"previous": None, "sha256": digest, "reason": None})
    return engagement


def list_all() -> list[EngagementStatus]:
    """All engagements, sorted by id. Makes a single call to Podman.

    Foreign directories are not included: `foreign_dirs` returns them.
    """
    containers = {}
    for entry in podman.list_containers(label=_label("engagement")):
        container = _parse_container(entry)
        if container is not None:
            containers[container.engagement_id] = container

    directories = {path.name: path for path in _list_dirs()}
    statuses = []
    for engagement_id in sorted(set(directories) | set(containers)):
        path = directories.get(engagement_id)
        if path is None:
            path = paths.workspace_dir(engagement_id)
        found = _inspect(engagement_id, path, containers.get(engagement_id))
        if found.marker is not None or found.container is not None:
            statuses.append(_status(found))
    return statuses


def foreign_dirs() -> list[ForeignDir]:
    """The directories that sit among the workspaces without being one, sorted by name."""
    foreign = []
    for path in _list_dirs():
        try:
            _read_marker(path)
        except _InvalidMarkerError as error:
            foreign.append(ForeignDir(path, str(error)))
    return foreign


def get_status(engagement_id: str) -> EngagementStatus:
    """State of an engagement. Raises `HdockError` if it does not exist."""
    return _status(_find(engagement_id))


def validate(engagement_id: str) -> Validation:
    """Checks `engagement.yaml` and `scope.yaml`. Returns every problem, not only the first.

    Raises `HdockError` if there is no workspace.
    """
    return _validate(_find(engagement_id))


def _validate(found: _Found) -> Validation:
    _check_workspace(found)
    loaded = metadata.load(found.path)
    checked = scope.load(found.path, audit=loaded.kind == Kind.AUDIT)
    return Validation(
        workspace=found.path,
        engagement=loaded.engagement,
        scope=checked.scope,
        scope_content=checked.content,
        problems=(*loaded.report.problems, *checked.report.problems),
        warnings=(*loaded.report.warnings, *checked.report.warnings),
    )


def scope_status(engagement_id: str) -> ScopeStatus:
    """What the scope says, and whether it is recorded. Changes nothing.

    Raises `HdockError` if there is no workspace.
    """
    found = _find(engagement_id)
    _check_workspace(found)
    audit = metadata.load(found.path).kind == Kind.AUDIT
    checked = scope.load(found.path, audit)
    change = None
    if checked.content is not None:
        change = scope_versions.find_change(found.path, checked.content)
    return ScopeStatus(found.path / scope.FILE_NAME, audit, checked, change)


def record_scope(
    engagement_id: str, reason: str | None, expected: str | None = None
) -> ScopeStatus:
    """Records what is in `scope.yaml` now. Does nothing if it is the version recorded last.

    It can be incomplete, but not wrong. `expected` is the SHA-256 of what the user has seen.
    """
    status = scope_status(engagement_id)
    if status.checked.scope is None:
        lines = ["Cannot record {} until this is fixed:".format(status.file)]
        lines.extend("  " + str(problem) for problem in status.checked.report.problems)
        raise HdockError("\n".join(lines))
    change = status.change
    if expected is not None and (change is None or change.sha256 != expected):
        raise HdockError("{} has changed again. Repeat the command.".format(status.file))
    if change is None:
        return status
    reason = (reason or "").strip() or None
    if reason is None and change.needs_reason:
        raise UsageError("Say why the scope changed: the reason cannot be empty.")
    lost = journal.restore(status.file.parent)
    _record_scope(status.file.parent, change, reason)
    return replace(status, warning=lost)


def _record_scope(workspace: Path, change: Change, reason: str | None) -> None:
    scope_versions.keep(workspace, change.content)
    scope_versions.record(workspace, change.previous, change.sha256, reason)


def start(engagement_id: str) -> ActionResult:
    """Starts the container, if both files of the engagement are complete and valid.

    If there is no container, it creates another one like the first, with the same image. Without
    that image it raises `HdockError`.

    Raises `UnrecordedScopeError` if the scope was changed by hand since it was last recorded, or
    if the log has no version of it.
    Before the first start there is nothing to explain, and it is recorded without a reason.
    Outside the dates of the engagement it only warns.
    """
    result, _ = _start(engagement_id)
    return result


def _start(engagement_id: str) -> tuple[ActionResult, dict[str, Any]]:
    """The result, and what the log has to say about the moment it is done."""
    found = _find(engagement_id)
    _check_workspace(found)
    validation = _validate(found)
    if validation.problems:
        raise HdockError(
            "{} is not ready. Fix this first:\n{}".format(engagement_id, validation.summary)
        )
    if found.container is None:
        _check_image(validation.engagement)
    elif not found.matches:
        raise HdockError(
            "{}\nIt will not be started, to avoid working on another engagement's data. Put its "
            "original directory back at {}, or delete the container with: {} rm {}".format(
                _mismatch(engagement_id), found.path, constants.APP_NAME, engagement_id
            )
        )
    else:
        _check_mount(found.container, found.path)
    change = scope_versions.find_change(found.path, validation.scope_content)
    if change is not None and change.needs_reason:
        raise UnrecordedScopeError(engagement_id, change)
    # Even if there is nothing to log here: the shell needs its directory.
    lost = journal.restore(found.path)
    if change is not None:
        _record_scope(found.path, change, None)
    if found.container is None:
        lost = _joined(lost, _recreate(found, validation.engagement))
        found = _find(engagement_id)
    warning, detail = _check_dates(validation.engagement)
    warning = _joined(warning, lost)
    if found.container.state == "running":
        return ActionResult(changed=False, warning=warning), detail
    try:
        result = _perform(found, "start", podman.start_container, detail)
    except PodmanError as error:
        if lost is None:
            raise
        raise PodmanError("{}\n{}".format(error, lost)) from error
    return replace(result, warning=_joined(warning, result.warning)), detail


def _check_image(engagement: Engagement) -> None:
    """Raises `HdockError` if a container like the first one cannot be created again."""
    if not images.is_available(engagement.image_id):
        raise HdockError(
            "Engagement {} has no container, and its image no longer exists: {} ({}).\n"
            "Without that image it cannot be used again. Its files are kept, and you can save "
            "them with: {} archive {}".format(
                engagement.id,
                engagement.image_tag,
                engagement.image_id,
                constants.APP_NAME,
                engagement.id,
            )
        )


def _recreate(found: _Found, engagement: Engagement) -> str:
    """Creates another container like the first one, stopped. Returns a warning for the user."""
    settings = _mountable_settings()
    paths.ensure_base_dirs()
    with TemporaryDirectory(prefix=constants.APP_NAME + "-create-") as directory:
        id_file = Path(directory) / "container-id"
        try:
            _create_container(engagement, found.marker, found.path, settings.shared_dir, id_file)
        except PodmanError as error:
            _discard_created(id_file)
            _record_failed(found.path, "recreate", error)
            raise
        except BaseException:
            _discard_created(id_file)
            raise
    detail = {"image": engagement.image_tag, "image_id": engagement.image_id}
    lost = _record_done(found.path, "recreate", detail)
    warning = (
        "{}: it had no container, so there is a new one with the same image. What was in the "
        "previous one outside {} is lost.".format(engagement.id, constants.WORKSPACE_TARGET)
    )
    return _joined(warning, lost)


def _check_dates(engagement: Engagement) -> tuple[str | None, dict[str, Any]]:
    """A warning, and the detail for the log, if today is not a day of the engagement."""
    today = _now().date()
    if engagement.start is not None and today < engagement.start:
        text = "it does not begin until {}".format(engagement.start)
    elif engagement.expected_end is not None and today > engagement.expected_end:
        text = "it was expected to end on {}".format(engagement.expected_end)
    else:
        return None, {}
    dates = "{}/{}".format(engagement.start, engagement.expected_end)
    return "{}: {}.".format(engagement.id, text), {"outside_dates": dates}


def stop(engagement_id: str) -> ActionResult:
    """Stops the container and closes any open sessions."""
    found = _find(engagement_id)
    if found.container is None:
        raise _no_container(engagement_id)
    if found.container.state in _STOPPED_STATES:
        return ActionResult(changed=False)
    return _perform(found, "stop", podman.stop_container)


def remove_container(engagement_id: str) -> ActionResult:
    """Deletes the container. The workspace is never touched."""
    found = _find(engagement_id)
    if found.container is None:
        return ActionResult(changed=False)
    return _perform(found, "rm", podman.remove_container)


def discard_container(engagement_id: str) -> None:
    """Deletes the container, if any, without logging it in the workspace, which goes next."""
    container = _find(engagement_id).container
    if container is not None:
        podman.remove_container(container.id)


def open_shell(
    engagement_id: str,
    terminal: str,
    color_support: str,
    on_ready: Callable[[ActionResult], None],
) -> ShellResult:
    """Opens zsh in the user's terminal and waits for it to finish.

    `terminal` and `color_support` are the host's `TERM` and `COLORTERM`, empty if not set.
    `on_ready` is called before opening it, with the result of starting the container.
    """
    result, dates = _start(engagement_id)
    on_ready(result)
    found = _find(engagement_id)
    if not found.matches:
        raise HdockError("Engagement {} changed while it was being opened.".format(engagement_id))
    workspace = found.path
    container = found.container

    session = _new_session()
    environment = {constants.APP_NAME.upper() + "_SESSION": session}
    environment["TERM"] = _supported_terminal(workspace, container, terminal)
    if color_support:
        environment["COLORTERM"] = color_support

    detail = {"session": session}
    try:
        journal.record(workspace, "shell_open", "ok", {**detail, **dates})
    except JournalError as error:
        raise JournalError(
            "The shell was not opened, because it would not be logged.\n" + str(error)
        ) from error
    podman.open_shell(container.id, environment)
    lost = _record_done(workspace, "shell_close", detail)

    container = _find_container(engagement_id)
    running = container is not None and container.state == "running"
    return ShellResult(running, warning=lost)


def _new_session() -> str:
    """Same format as the one `logging.zsh` generates when it is not given any."""
    return _now().strftime("%Y%m%dT%H%M%S") + "-" + secrets.token_hex(2)


def _supported_terminal(workspace: Path, container: _Container, terminal: str) -> str:
    """The host's `TERM`, or a common one if the container does not know it.

    It also checks that the container can be entered: later on, the exit code does not tell.
    """
    if not terminal:
        terminal = _DEFAULT_TERMINAL
    try:
        if podman.knows_terminal(container.id, terminal):
            return terminal
    except PodmanError as error:
        _record_failed(workspace, "shell_open", error)
        raise
    return _DEFAULT_TERMINAL


def _check_workspace(found: _Found) -> None:
    """Raises `HdockError` if it has no workspace of its own."""
    if found.foreign is not None:
        raise _foreign_error(found.path, found.foreign)
    if found.marker is None:
        raise HdockError("The workspace of {} is missing: {}".format(found.id, found.path))


def _no_container(engagement_id: str) -> HdockError:
    return HdockError(
        "Engagement {0} has no container, so there is nothing to stop. Its workspace is kept. "
        "To create the container again, use: {1} start {0}".format(
            engagement_id, constants.APP_NAME
        )
    )


def _foreign_error(path: Path, reason: str) -> HdockError:
    return HdockError(
        "{} is not an {} workspace ({}), so it is left alone.".format(
            path, constants.APP_NAME, reason
        )
    )


def _mismatch(engagement_id: str) -> str:
    return "{}: the container was not created for the directory that now has its name.".format(
        engagement_id
    )


def _check_available(engagement_id: str, workspace: Path) -> None:
    if workspace.exists() or workspace.is_symlink():
        try:
            _read_marker(workspace)
        except _InvalidMarkerError as error:
            raise HdockError(
                "{} already exists and is not an {} workspace ({}). Use another identifier, or "
                "move it or delete it yourself.".format(workspace, constants.APP_NAME, error)
            ) from error
        raise HdockError(
            "The workspace {0} already exists. Use another identifier, or go on with this one: "
            "{1} start {2}\nTo free its name, deleting its data: {1} rm {2} --data".format(
                workspace, constants.APP_NAME, engagement_id
            )
        )
    if _find_container(engagement_id) is not None:
        raise HdockError(
            "The container of {} already exists, although its workspace does not. Use another "
            "identifier, or delete it with: {} rm {}".format(
                engagement_id, constants.APP_NAME, engagement_id
            )
        )


def _make_temporary(workspaces_dir: Path) -> Path:
    try:
        # Next to its destination, so that the rename is atomic.
        return Path(mkdtemp(prefix=".create-", dir=workspaces_dir))
    except OSError as error:
        raise HdockError("Cannot write to {}: {}".format(workspaces_dir, error.strerror)) from error


def _fill_workspace(directory: Path, engagement: Engagement, scope_content: bytes | None) -> str:
    """Returns the SHA-256 of the scope, whose copy is already in the logs."""
    for name in _DIRECTORIES:
        (directory / name).mkdir(mode=0o700)
    with resources.as_file(resources.files("hdock") / "resources" / "workspace") as template:
        for file in template.rglob("*"):
            if file.is_file():
                shutil.copyfile(file, directory / file.relative_to(template))
    if scope_content is not None:
        (directory / scope.FILE_NAME).write_bytes(scope_content)
    metadata.write(directory, engagement)
    # From now on, if it is missing, it was deleted.
    (directory / journal.MANAGEMENT_LOG).touch()
    return scope_versions.keep(directory, documents.read_bytes(directory / scope.FILE_NAME))


def _write_marker(directory: Path, engagement_id: str, marker: _Marker) -> None:
    content = {
        "schema_version": _MARKER_VERSION,
        "uuid": marker.uuid,
        "id": engagement_id,
        "created_at": marker.created_at.isoformat(),
    }
    file = directory / _MARKER_NAME
    file.write_text(json.dumps(content) + "\n", encoding="utf-8")
    file.chmod(0o400)


def _read_marker(directory: Path) -> _Marker:
    """Raises `_InvalidMarkerError` if the directory is not an hdock workspace."""
    file = directory / _MARKER_NAME
    try:
        # lstat, so as not to follow a link. Reading a pipe would block.
        if not stat.S_ISREG(file.lstat().st_mode):
            raise _InvalidMarkerError("its marker is not a regular file")
        content = json.loads(file.read_bytes())
        version = _field(content, "schema_version", int)
        if version != _MARKER_VERSION:
            raise ValueError("unknown schema_version {}".format(version))
        identity = str(uuid.UUID(_field(content, "uuid", str)))
        engagement_id = _field(content, "id", str)
        if not paths.is_valid_engagement_id(engagement_id):
            raise ValueError("invalid id: {!r}".format(engagement_id))
        marker = _Marker(identity, _date(content, "created_at"))
    except (FileNotFoundError, NotADirectoryError) as error:
        raise _InvalidMarkerError("it has no marker") from error
    except OSError as error:
        raise _InvalidMarkerError("its marker cannot be read: {}".format(error.strerror)) from error
    except ValueError as error:
        raise _InvalidMarkerError("its marker is damaged: {}".format(error)) from error
    if engagement_id != directory.name:
        raise _InvalidMarkerError("its marker belongs to {}".format(engagement_id))
    return marker


def _mountable_settings() -> Settings:
    settings = paths.load_settings()
    for directory in (settings.workspaces_dir, settings.shared_dir):
        if "," in str(directory):
            raise HdockError(
                "Podman does not allow commas in the path of a mount: {}".format(directory)
            )
    return settings


def _create_container(
    engagement: Engagement, marker: _Marker, workspace: Path, shared_dir: Path, id_file: Path
) -> None:
    podman.create_container(
        image_id=engagement.image_id,
        name=constants.CONTAINER_PREFIX + engagement.id,
        hostname=engagement.id,
        network=_NETWORK,
        mounts=[
            podman.Mount(workspace, constants.WORKSPACE_TARGET),
            # On top of the previous one: it cannot be changed or deleted from the container.
            podman.Mount(
                workspace / _MARKER_NAME,
                constants.WORKSPACE_TARGET + "/" + _MARKER_NAME,
                read_only=True,
            ),
            podman.Mount(shared_dir, constants.SHARED_TARGET, read_only=True),
        ],
        environment={constants.APP_NAME.upper() + "_ENGAGEMENT": engagement.id},
        labels={
            _label("managed"): "true",
            _label("engagement"): engagement.id,
            _label("workspace-uuid"): marker.uuid,
        },
        id_file=id_file,
    )


def _discard_created(id_file: Path) -> None:
    """Deletes the container Podman was creating, if it got to do it."""
    if id_file.exists():
        container_id = id_file.read_text(encoding="utf-8").strip()
        if container_id:
            podman.remove_container(container_id)


def _undo(temporary: Path, workspace: Path, id_file: Path) -> None:
    """Deletes only what this call to `create` has created."""
    try:
        _discard_created(id_file)
    finally:
        # If the temporary directory is gone, it has become the workspace.
        created = workspace
        if temporary.exists():
            created = temporary
        shutil.rmtree(created)


def _find(engagement_id: str) -> _Found:
    """Workspace and container. Raises `HdockError` if neither of them exists."""
    path = paths.workspace_dir(engagement_id)
    found = _inspect(engagement_id, path, _find_container(engagement_id))
    if found.marker is None and found.container is None:
        if found.foreign is not None:
            raise _foreign_error(path, found.foreign)
        raise HdockError(
            "Engagement {} does not exist. See the existing ones with: {} ls".format(
                engagement_id, constants.APP_NAME
            )
        )
    return found


def _inspect(engagement_id: str, path: Path, container: _Container | None) -> _Found:
    marker = None
    foreign = None
    if path.is_dir():
        try:
            marker = _read_marker(path)
        except _InvalidMarkerError as error:
            foreign = str(error)
    return _Found(engagement_id, path, marker, foreign, container)


def _find_container(engagement_id: str) -> _Container | None:
    name = constants.CONTAINER_PREFIX + engagement_id
    for entry in podman.list_containers():
        if name not in _names(entry):
            continue
        container = _parse_container(entry)
        if container is None:
            raise HdockError(
                "The container {} was not created by {}, so it is left alone.".format(
                    name, constants.APP_NAME
                )
            )
        return container
    return None


def _parse_container(entry: dict[str, Any]) -> _Container | None:
    """None if it is not hdock's: its label and its name must match."""
    labels = entry.get("Labels") or {}
    engagement_id = labels.get(_label("engagement"))
    if engagement_id is None or constants.CONTAINER_PREFIX + engagement_id not in _names(entry):
        return None
    # This label is inherited from the image.
    modes = tuple(mode for mode in labels.get(_label("modes"), "").split(",") if mode)
    workspace_uuid = labels.get(_label("workspace-uuid"))
    return _Container(entry["Id"], engagement_id, entry["State"], modes, workspace_uuid)


def _names(entry: dict[str, Any]) -> list[str]:
    return entry.get("Names") or []


def _list_dirs() -> list[Path]:
    """The non-hidden directories found where the workspaces are, whether hdock's or not."""
    directory = paths.load_settings().workspaces_dir
    try:
        return sorted(
            item for item in directory.iterdir() if item.is_dir() and not item.name.startswith(".")
        )
    except FileNotFoundError:
        return []
    except OSError as error:
        raise HdockError("Cannot read {}: {}".format(directory, error.strerror)) from error


def _status(found: _Found) -> EngagementStatus:
    container = found.container
    modes = ()
    if container is None:
        state = State.NO_CONTAINER
    else:
        modes = container.modes
        if container.state in _STOPPED_STATES:
            state = State.STOPPED
        else:
            state = State.RUNNING
    if found.marker is None:
        problem = "its workspace is missing, {}".format(found.path)
        if found.foreign is not None:
            problem = "{} is not an {} workspace ({})".format(
                found.path, constants.APP_NAME, found.foreign
            )
        warning = "{}: the container exists, but {}.".format(found.id, problem)
        return EngagementStatus(
            id=found.id,
            state=State.NO_WORKSPACE,
            modes=modes,
            engagement=None,
            created_at=None,
            warning=warning,
            foreign=found.foreign is not None,
        )

    engagement = None
    warnings = []
    mismatched = container is not None and not found.matches
    if mismatched:
        warnings.append(_mismatch(found.id))
    try:
        engagement = metadata.read(found.path)
        modes = engagement.modes
    except HdockError as error:
        warnings.append(str(error))
    warning = None
    if warnings:
        warning = "\n".join(warnings)
    return EngagementStatus(
        id=found.id,
        state=state,
        modes=modes,
        engagement=engagement,
        created_at=found.marker.created_at,
        warning=warning,
        mismatched=mismatched,
    )


def _check_mount(container: _Container, workspace: Path) -> None:
    source = podman.mount_source(container.id, constants.WORKSPACE_TARGET)
    if source is None or source.resolve() != workspace.resolve():
        raise HdockError(
            "The container does not use the expected workspace, so it will not be started.\n"
            "Expected: {}\nMounted:  {}".format(workspace, source)
        )


def _perform(
    found: _Found,
    action: str,
    operation: Callable[[str], None],
    detail: dict[str, Any] | None = None,
) -> ActionResult:
    """Runs an action on the container and logs it, even if it fails.

    Writes to the workspace only if it is the container's own.
    """
    try:
        operation(found.container.id)
    except PodmanError as error:
        if found.matches:
            _record_failed(found.path, action, error)
        raise
    if not found.matches:
        reason = "The workspace is missing"
        if found.marker is not None or found.foreign is not None:
            reason = "The directory {} is not the container's".format(found.path)
        return ActionResult(changed=True, warning="{}: the action is not logged.".format(reason))
    return ActionResult(changed=True, warning=_record_done(found.path, action, detail or {}))


def _joined(*warnings: str | None) -> str | None:
    found = [warning for warning in warnings if warning is not None]
    if not found:
        return None
    return "\n".join(found)


def _record_done(workspace: Path, action: str, detail: dict[str, Any]) -> str | None:
    """Returns a warning if part of the logs was missing."""
    try:
        lost = journal.restore(workspace)
        journal.record(workspace, action, "ok", detail)
    except JournalError as error:
        raise JournalError(
            "The action {} was done, but it was not logged.\n{}".format(action, error)
        ) from error
    return lost


def _record_failed(workspace: Path, action: str, failure: PodmanError) -> None:
    """Raises `PodmanError` if there is something to add to the failure."""
    try:
        lost = journal.restore(workspace)
        journal.record(workspace, action, "error", {"error": str(failure)})
    except JournalError as error:
        raise PodmanError(
            "{}\nIn addition, the failure was not logged: {}".format(failure, error)
        ) from failure
    if lost is not None:
        raise PodmanError("{}\n{}".format(failure, lost)) from failure


def _field(table: Any, key: str, expected: type) -> Any:
    if not isinstance(table, dict) or key not in table:
        raise ValueError("{} is missing".format(key))
    value = table[key]
    # isinstance will not do: True is also an int.
    if type(value) is not expected:
        raise ValueError("{} is not of the expected type: {!r}".format(key, value))
    return value


def _date(table: dict[str, Any], key: str) -> datetime:
    value = datetime.fromisoformat(_field(table, key, str))
    if value.tzinfo is None:
        raise ValueError("{} does not include the time zone".format(key))
    return value


def _label(name: str) -> str:
    return constants.LABEL_PREFIX + "." + name


def _now() -> datetime:
    """Local time with its time zone."""
    return datetime.now().astimezone()
