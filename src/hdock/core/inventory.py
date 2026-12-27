"""Which engagements there are: the workspaces on the host, each one with its container."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path

from hdock.constants import APP_NAME
from hdock.core import containers, markers, metadata, paths
from hdock.core.containers import Container
from hdock.core.errors import HdockError
from hdock.core.markers import InvalidMarkerError, Marker
from hdock.core.metadata import Engagement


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
class Found:
    """What there is of an engagement, for the rest of `core`.

    Without `marker` there is no workspace: either the directory is missing, or it is foreign
    and `foreign` says why.
    """

    id: str
    path: Path
    marker: Marker | None
    foreign: str | None
    container: Container | None

    @property
    def matches(self) -> bool:
        """Whether the container was created for this workspace."""
        return (
            self.marker is not None
            and self.container is not None
            and self.container.workspace_uuid == self.marker.uuid
        )

    @property
    def mismatch(self) -> str:
        """What to say if it has both, but they do not match."""
        return "{}: the container was not created for the directory that now has its name.".format(
            self.id
        )

    def check_workspace(self) -> None:
        """Raises `HdockError` if it has no workspace of its own."""
        if self.foreign is not None:
            raise HdockError(
                "{} is not an {} workspace ({}), so it is left alone.".format(
                    self.path, APP_NAME, self.foreign
                )
            )
        if self.marker is None:
            raise HdockError("The workspace of {} is missing: {}".format(self.id, self.path))


def list_all() -> list[EngagementStatus]:
    """All engagements, sorted by id. Makes a single call to Podman.

    Foreign directories are not included: `foreign_dirs` returns them.
    """
    by_id = containers.find_all()
    directories = {path.name: path for path in _list_dirs()}
    statuses = []
    for engagement_id in sorted(set(directories) | set(by_id)):
        path = directories.get(engagement_id)
        if path is None:
            path = paths.workspace_dir(engagement_id)
        found = _inspect(engagement_id, path, by_id.get(engagement_id))
        if found.marker is not None or found.container is not None:
            statuses.append(_status(found))
    return statuses


def foreign_dirs() -> list[ForeignDir]:
    """The directories that sit among the workspaces without being one, sorted by name."""
    foreign = []
    for path in _list_dirs():
        try:
            markers.read(path)
        except InvalidMarkerError as error:
            foreign.append(ForeignDir(path, str(error)))
    return foreign


def get_status(engagement_id: str) -> EngagementStatus:
    """State of an engagement. Raises `HdockError` if it does not exist."""
    return _status(find(engagement_id))


def find(engagement_id: str) -> Found:
    """Workspace and container. Raises `HdockError` if neither of them exists."""
    path = paths.workspace_dir(engagement_id)
    found = _inspect(engagement_id, path, containers.find(engagement_id))
    if found.marker is None and found.container is None:
        if found.foreign is not None:
            found.check_workspace()
        raise HdockError(
            "Engagement {} does not exist. See the existing ones with: {} ls".format(
                engagement_id, APP_NAME
            )
        )
    return found


def workspace_path(engagement_id: str) -> Path:
    """Directory of an engagement. Raises `HdockError` if it is missing or is not hdock's.

    It does not ask Podman, so it does not know whether the engagement has a container.
    """
    found = _inspect(engagement_id, paths.workspace_dir(engagement_id), None)
    found.check_workspace()
    return found.path


def _inspect(engagement_id: str, path: Path, container: Container | None) -> Found:
    marker = None
    foreign = None
    if path.is_dir():
        try:
            marker = markers.read(path)
        except InvalidMarkerError as error:
            foreign = str(error)
    return Found(engagement_id, path, marker, foreign, container)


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


def _status(found: Found) -> EngagementStatus:
    if found.marker is None:
        return _status_without_workspace(found)
    state = State.NO_CONTAINER
    modes = ()
    if found.container is not None:
        modes = found.container.modes
        state = State.RUNNING
        if found.container.is_stopped:
            state = State.STOPPED
    engagement = None
    warnings = []
    mismatched = found.container is not None and not found.matches
    if mismatched:
        warnings.append(found.mismatch)
    try:
        engagement = metadata.read(found.path)
        modes = engagement.modes
    except HdockError as error:
        warnings.append(str(error))
    return EngagementStatus(
        id=found.id,
        state=state,
        modes=modes,
        engagement=engagement,
        created_at=found.marker.created_at,
        warning="\n".join(warnings) or None,
        mismatched=mismatched,
    )


def _status_without_workspace(found: Found) -> EngagementStatus:
    problem = "its workspace is missing, {}".format(found.path)
    if found.foreign is not None:
        problem = "{} is not an {} workspace ({})".format(found.path, APP_NAME, found.foreign)
    return EngagementStatus(
        id=found.id,
        state=State.NO_WORKSPACE,
        modes=found.container.modes,
        engagement=None,
        created_at=None,
        warning="{}: the container exists, but {}.".format(found.id, problem),
        foreign=found.foreign is not None,
    )
