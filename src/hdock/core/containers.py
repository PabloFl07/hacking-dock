"""The container of an engagement: what Podman says of it, and how it is created."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from hdock import constants
from hdock.core import markers, paths, podman
from hdock.core.errors import HdockError
from hdock.core.markers import Marker
from hdock.core.metadata import Engagement
from hdock.core.paths import Settings

_NETWORK = "pasta"
_STOPPED_STATES = frozenset({"configured", "created", "exited", "stopped"})


@dataclass(frozen=True)
class Container:
    """`state` is Podman's. In some of them, such as paused, it is neither running nor stopped."""

    id: str
    engagement_id: str
    state: str
    modes: tuple[str, ...]
    workspace_uuid: str | None

    @property
    def is_running(self) -> bool:
        return self.state == "running"

    @property
    def is_stopped(self) -> bool:
        return self.state in _STOPPED_STATES


def find_all() -> dict[str, Container]:
    """hdock's containers, by the id of their engagement. Makes a single call to Podman."""
    found = {}
    for entry in podman.list_containers(label=podman.label("engagement")):
        container = _parse(entry)
        if container is not None:
            found[container.engagement_id] = container
    return found


def find(engagement_id: str) -> Container | None:
    """Raises `HdockError` if there is one with its name that is not hdock's."""
    name = constants.CONTAINER_PREFIX + engagement_id
    for entry in podman.list_containers():
        if name not in podman.names(entry):
            continue
        container = _parse(entry)
        if container is None:
            raise HdockError(
                "The container {} was not created by {}, so it is left alone.".format(
                    name, constants.APP_NAME
                )
            )
        return container
    return None


def mountable_settings() -> Settings:
    """The settings. Raises `HdockError` if Podman cannot mount their directories."""
    settings = paths.load_settings()
    for directory in (settings.workspaces_dir, settings.shared_dir):
        if "," in str(directory):
            raise HdockError(
                "Podman does not allow commas in the path of a mount: {}".format(directory)
            )
    return settings


@contextmanager
def discarded_on_failure() -> Iterator[Path]:
    """Gives the `id_file` for `create`. If anything fails inside, the container is deleted."""
    with TemporaryDirectory(prefix=constants.APP_NAME + "-create-") as directory:
        id_file = Path(directory) / "container-id"
        try:
            yield id_file
        except BaseException:
            _discard(id_file)
            raise


def create(
    engagement: Engagement, marker: Marker, workspace: Path, shared_dir: Path, id_file: Path
) -> None:
    """Creates it, stopped. `id_file` comes from `discarded_on_failure`."""
    podman.create_container(
        image_id=engagement.image_id,
        name=constants.CONTAINER_PREFIX + engagement.id,
        hostname=engagement.id,
        network=_NETWORK,
        mounts=[
            podman.Mount(workspace, constants.WORKSPACE_TARGET),
            # On top of the previous one: it cannot be changed or deleted from the container.
            podman.Mount(
                workspace / markers.NAME,
                constants.WORKSPACE_TARGET + "/" + markers.NAME,
                read_only=True,
            ),
            podman.Mount(shared_dir, constants.SHARED_TARGET, read_only=True),
        ],
        environment={constants.APP_NAME.upper() + "_ENGAGEMENT": engagement.id},
        labels={
            podman.label("managed"): "true",
            podman.label("engagement"): engagement.id,
            podman.label("workspace-uuid"): marker.uuid,
        },
        id_file=id_file,
    )


def check_mount(container: Container, workspace: Path) -> None:
    """Raises `HdockError` if what it has mounted is not that workspace."""
    source = podman.mount_source(container.id, constants.WORKSPACE_TARGET)
    if source is None or source.resolve() != workspace.resolve():
        raise HdockError(
            "The container does not use the expected workspace, so it will not be started.\n"
            "Expected: {}\nMounted:  {}".format(workspace, source)
        )


def _discard(id_file: Path) -> None:
    """Deletes the container Podman was creating, if it got to do it."""
    if id_file.exists():
        container_id = id_file.read_text(encoding="utf-8").strip()
        if container_id:
            podman.remove_container(container_id)


def _parse(entry: dict[str, Any]) -> Container | None:
    """None if it is not hdock's: its label and its name must match."""
    labels = entry.get("Labels") or {}
    engagement_id = labels.get(podman.label("engagement"))
    if engagement_id is None:
        return None
    if constants.CONTAINER_PREFIX + engagement_id not in podman.names(entry):
        return None
    # This label is inherited from the image.
    modes = tuple(mode for mode in labels.get(podman.label("modes"), "").split(",") if mode)
    workspace_uuid = labels.get(podman.label("workspace-uuid"))
    return Container(entry["Id"], engagement_id, entry["State"], modes, workspace_uuid)
