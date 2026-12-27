"""Creating an engagement: its workspace and its container, or nothing if anything fails."""

import shutil
import uuid
from dataclasses import replace
from importlib import resources
from pathlib import Path
from tempfile import mkdtemp

from hdock.constants import APP_NAME
from hdock.core import (
    clock,
    containers,
    documents,
    journal,
    markers,
    metadata,
    paths,
    scope,
    scope_versions,
)
from hdock.core.errors import HdockError
from hdock.core.images import Image
from hdock.core.markers import InvalidMarkerError, Marker
from hdock.core.metadata import AuditDetails, Engagement, Kind

# In order: each directory comes after the one that contains it.
_DIRECTORIES = ("notes", "notes/findings", "evidence", *journal.DIRECTORIES)


def check_available(engagement_id: str) -> None:
    """Raises `HdockError` if the id is taken, to know it before asking for anything else."""
    workspace = paths.workspace_dir(engagement_id)
    if workspace.exists() or workspace.is_symlink():
        try:
            markers.read(workspace)
        except InvalidMarkerError as error:
            raise HdockError(
                "{} already exists and is not an {} workspace ({}). Use another identifier, or "
                "move it or delete it yourself.".format(workspace, APP_NAME, error)
            ) from error
        raise HdockError(
            "The workspace {0} already exists. Use another identifier, or go on with this one: "
            "{1} start {2}\nTo free its name, deleting its data: {1} rm {2} --data".format(
                workspace, APP_NAME, engagement_id
            )
        )
    if containers.find(engagement_id) is not None:
        raise HdockError(
            "The container of {} already exists, although its workspace does not. Use another "
            "identifier, or delete it with: {} rm {}".format(engagement_id, APP_NAME, engagement_id)
        )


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
    settings = containers.mountable_settings()
    check_available(engagement_id)
    engagement = _describe(engagement_id, image, description, audit)
    metadata.check_texts(engagement)
    marker = Marker(str(uuid.uuid4()), engagement.created_at)
    paths.ensure_base_dirs()
    temporary = _make_temporary(settings.workspaces_dir)
    try:
        digest = _fill_workspace(temporary, engagement, scope_content)
        markers.write(temporary, engagement_id, marker)
        temporary.rename(workspace)
        with containers.discarded_on_failure() as id_file:
            containers.create(engagement, marker, workspace, settings.shared_dir, id_file)
    except OSError as error:
        _delete_created(temporary, workspace)
        raise HdockError(
            "Cannot create the workspace {}: {}".format(workspace, error.strerror)
        ) from error
    except BaseException:
        _delete_created(temporary, workspace)
        raise
    journal.record_done(workspace, "create", {"image": image.tag})
    journal.record_done(workspace, "scope", scope_versions.detail(None, digest, None))
    return engagement


def _describe(
    engagement_id: str, image: Image, description: str, audit: AuditDetails | None
) -> Engagement:
    engagement = Engagement(
        id=engagement_id,
        description=description,
        created_at=clock.now().replace(microsecond=0),
        image_tag=image.tag,
        image_id=image.id,
        modes=image.modes,
        base_digest=image.base_digest,
        image_built_at=image.built_at,
    )
    if audit is None:
        return engagement
    return replace(
        engagement,
        kind=Kind.AUDIT,
        client=audit.client,
        start=audit.start,
        expected_end=audit.expected_end,
        authorization=audit.authorization,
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


def _delete_created(temporary: Path, workspace: Path) -> None:
    """Deletes only what this call to `create` has created."""
    # If the temporary directory is gone, it has become the workspace.
    created = workspace
    if temporary.exists():
        created = temporary
    shutil.rmtree(created)
