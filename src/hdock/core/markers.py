"""The marker of a workspace: the file that tells hdock's directories from any other.

The container sees it read-only, so it can be trusted more than the rest of the workspace.
"""

import json
import stat
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from hdock.constants import APP_NAME
from hdock.core import paths

NAME = "." + APP_NAME
_VERSION = 1


@dataclass(frozen=True)
class Marker:
    """Identity of a workspace. Written when it is created, and never changed."""

    uuid: str
    created_at: datetime


class InvalidMarkerError(Exception):
    """The directory is not an hdock workspace. The message is the reason."""


def write(directory: Path, engagement_id: str, marker: Marker) -> None:
    content = {
        "schema_version": _VERSION,
        "uuid": marker.uuid,
        "id": engagement_id,
        "created_at": marker.created_at.isoformat(),
    }
    file = directory / NAME
    file.write_text(json.dumps(content) + "\n", encoding="utf-8")
    file.chmod(0o400)


def read(directory: Path) -> Marker:
    """Raises `InvalidMarkerError` if the directory is not an hdock workspace."""
    file = directory / NAME
    try:
        # lstat, so as not to follow a link. Reading a pipe would block.
        if not stat.S_ISREG(file.lstat().st_mode):
            raise InvalidMarkerError("its marker is not a regular file")
        engagement_id, marker = _parse(json.loads(file.read_bytes()))
    except (FileNotFoundError, NotADirectoryError) as error:
        raise InvalidMarkerError("it has no marker") from error
    except OSError as error:
        raise InvalidMarkerError("its marker cannot be read: {}".format(error.strerror)) from error
    except ValueError as error:
        raise InvalidMarkerError("its marker is damaged: {}".format(error)) from error
    if engagement_id != directory.name:
        raise InvalidMarkerError("its marker belongs to {}".format(engagement_id))
    return marker


def _parse(content: Any) -> tuple[str, Marker]:
    """The id of the engagement and its marker. Raises `ValueError` if anything is wrong."""
    version = _field(content, "schema_version", int)
    if version != _VERSION:
        raise ValueError("unknown schema_version {}".format(version))
    identity = str(uuid.UUID(_field(content, "uuid", str)))
    engagement_id = _field(content, "id", str)
    if not paths.is_valid_engagement_id(engagement_id):
        raise ValueError("invalid id: {!r}".format(engagement_id))
    created_at = datetime.fromisoformat(_field(content, "created_at", str))
    if created_at.tzinfo is None:
        raise ValueError("created_at does not include the time zone")
    return engagement_id, Marker(identity, created_at)


def _field(table: Any, key: str, expected: type) -> Any:
    if not isinstance(table, dict) or key not in table:
        raise ValueError("{} is missing".format(key))
    value = table[key]
    # isinstance will not do: True is also an int.
    if type(value) is not expected:
        raise ValueError("{} is not of the expected type: {!r}".format(key, value))
    return value
