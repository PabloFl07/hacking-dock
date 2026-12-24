"""Engagements: a workspace on the host and a Podman container for each one."""

import json
import secrets
import shutil
import stat
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from importlib import resources
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp
from typing import Any

import yaml

from hdock import constants
from hdock.core import journal, paths, podman
from hdock.core.errors import HdockError, JournalError, PodmanError, UsageError
from hdock.core.images import Image

_SCHEMA_VERSION = 1
_TYPE = "lab"
_FILE_NAME = "engagement.yaml"
_MARKER_NAME = "." + constants.APP_NAME
_MARKER_VERSION = 1
_NETWORK = "pasta"
_DEFAULT_TERMINAL = "xterm-256color"
# In order: each directory comes after the one that contains it.
_DIRECTORIES = ("notes", "notes/findings", "evidence", "logs", "logs/history")
_STOPPED_STATES = frozenset({"configured", "created", "exited", "stopped"})


class State(StrEnum):
    RUNNING = "running"
    STOPPED = "stopped"
    NO_CONTAINER = "no container"
    NO_WORKSPACE = "no workspace"


@dataclass(frozen=True)
class Engagement:
    id: str
    description: str
    created_at: datetime
    image_tag: str
    image_id: str
    modes: tuple[str, ...]
    base_digest: str
    image_built_at: datetime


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


def create(engagement_id: str, image: Image, description: str = "") -> Engagement:
    """Creates the workspace and the container, stopped. If anything fails, leaves neither."""
    workspace = paths.workspace_dir(engagement_id)
    settings = paths.load_settings()
    for directory in (settings.workspaces_dir, settings.shared_dir):
        if "," in str(directory):
            raise HdockError(
                "Podman does not allow commas in the path of a mount: {}".format(directory)
            )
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
    marker = _Marker(str(uuid.uuid4()), engagement.created_at)
    paths.ensure_base_dirs()
    with TemporaryDirectory(prefix=constants.APP_NAME + "-create-") as directory:
        id_file = Path(directory) / "container-id"
        temporary = _make_temporary(settings.workspaces_dir)
        try:
            _fill_workspace(temporary, engagement)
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


def start(engagement_id: str) -> ActionResult:
    found = _find(engagement_id)
    if found.foreign is not None:
        raise _foreign_error(found.path, found.foreign)
    if found.marker is None:
        raise HdockError(
            "Cannot start {}: its workspace is missing, {}".format(engagement_id, found.path)
        )
    if found.container is None:
        raise _no_container(engagement_id)
    _read_engagement(found.path)
    if not found.matches:
        raise HdockError(
            "{}\nIt will not be started, to avoid working on another engagement's data. Put its "
            "original directory back at {}, or delete the container with: {} rm {}".format(
                _mismatch(engagement_id), found.path, constants.APP_NAME, engagement_id
            )
        )
    _check_mount(found.container, found.path)
    if found.container.state == "running":
        return ActionResult(changed=False)
    return _perform(found, "start", podman.start_container)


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
    engagement_id: str, terminal: str, color_support: str, on_start: Callable[[], None]
) -> bool:
    """Opens zsh in the user's terminal and waits for it to finish.

    `terminal` and `color_support` are the host's `TERM` and `COLORTERM`, empty if not set.
    `on_start` is called if the container had to be started. Returns False if the container is
    no longer running at the end.
    """
    if start(engagement_id).changed:
        on_start()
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
        journal.record(workspace, "shell_open", "ok", detail)
    except JournalError as error:
        raise JournalError(
            "The shell was not opened, because it would not be logged.\n" + str(error)
        ) from error
    podman.open_shell(container.id, environment)
    _record_done(workspace, "shell_close", detail)

    container = _find_container(engagement_id)
    return container is not None and container.state == "running"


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


def _no_container(engagement_id: str) -> HdockError:
    return HdockError(
        "Engagement {} no longer has a container, and it cannot be created again. "
        "Its workspace is kept. To go on, create another one with a different identifier.".format(
            engagement_id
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
            "The workspace {} already exists. Use another identifier, or free this one with: "
            "{} rm {} --data".format(workspace, constants.APP_NAME, engagement_id)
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


def _fill_workspace(directory: Path, engagement: Engagement) -> None:
    for name in _DIRECTORIES:
        (directory / name).mkdir(mode=0o700)
    with resources.as_file(resources.files("hdock") / "resources" / "workspace") as template:
        for file in template.rglob("*.md"):
            shutil.copyfile(file, directory / file.relative_to(template))
    content = yaml.safe_dump(_to_yaml(engagement), allow_unicode=True, sort_keys=False)
    (directory / _FILE_NAME).write_text(content, encoding="utf-8")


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


def _undo(temporary: Path, workspace: Path, id_file: Path) -> None:
    """Deletes only what this call to `create` has created."""
    try:
        if id_file.exists():
            container_id = id_file.read_text(encoding="utf-8").strip()
            if container_id:
                podman.remove_container(container_id)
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
        engagement = _read_engagement(found.path)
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


def _perform(found: _Found, action: str, operation: Callable[[str], None]) -> ActionResult:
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
    _record_done(found.path, action, {})
    return ActionResult(changed=True)


def _record_done(workspace: Path, action: str, detail: dict[str, Any]) -> None:
    try:
        journal.record(workspace, action, "ok", detail)
    except JournalError as error:
        raise JournalError(
            "The action {} was done, but it was not logged.\n{}".format(action, error)
        ) from error


def _record_failed(workspace: Path, action: str, failure: PodmanError) -> None:
    try:
        journal.record(workspace, action, "error", {"error": str(failure)})
    except JournalError as error:
        raise PodmanError(
            "{}\nIn addition, the failure was not logged: {}".format(failure, error)
        ) from failure


def _to_yaml(engagement: Engagement) -> dict[str, Any]:
    return {
        "schema_version": _SCHEMA_VERSION,
        "id": engagement.id,
        "type": _TYPE,
        "description": engagement.description,
        "dates": {"created": engagement.created_at.isoformat()},
        "image": {
            "tag": engagement.image_tag,
            "id": engagement.image_id,
            "modes": list(engagement.modes),
            "base_digest": engagement.base_digest,
            "built_at": engagement.image_built_at.isoformat(),
        },
    }


def _read_engagement(workspace: Path) -> Engagement:
    """Reads `engagement.yaml`. Ignores unknown keys."""
    file = workspace / _FILE_NAME
    try:
        content = yaml.safe_load(file.read_bytes())
        return _parse_engagement(content, workspace.name)
    except OSError as error:
        raise HdockError("Cannot read {}: {}".format(file, error.strerror)) from error
    except (yaml.YAMLError, ValueError, UsageError) as error:
        raise HdockError("{} is damaged: {}".format(file, error)) from error


def _parse_engagement(content: Any, expected_id: str) -> Engagement:
    """Raises `ValueError` if a field is missing or not valid."""
    if _field(content, "schema_version", int) != _SCHEMA_VERSION:
        raise ValueError("schema_version must be {}".format(_SCHEMA_VERSION))
    if _field(content, "type", str) != _TYPE:
        raise ValueError("type must be {}".format(_TYPE))
    engagement_id = _field(content, "id", str)
    paths.validate_engagement_id(engagement_id)
    if engagement_id != expected_id:
        raise ValueError(
            "the id is {!r} and the directory, {!r}".format(engagement_id, expected_id)
        )
    image = _field(content, "image", dict)
    modes = _field(image, "modes", list)
    if not modes or not all(isinstance(mode, str) for mode in modes):
        raise ValueError("modes must be a list of strings")
    return Engagement(
        id=engagement_id,
        description=_field(content, "description", str),
        created_at=_date(_field(content, "dates", dict), "created"),
        image_tag=_field(image, "tag", str),
        image_id=_field(image, "id", str),
        modes=tuple(modes),
        base_digest=_field(image, "base_digest", str),
        image_built_at=_date(image, "built_at"),
    )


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
