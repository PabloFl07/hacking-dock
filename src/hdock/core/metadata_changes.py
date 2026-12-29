"""Changing the details of an engagement, in `engagement.yaml`, and recording each change.

Everything that changes it goes through `save`, whether it was written in the editor or in a form.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import date
from operator import attrgetter
from pathlib import Path
from typing import Any

from hdock.constants import APP_NAME
from hdock.core import documents, drafts, host, inventory, journal, metadata
from hdock.core.errors import HdockError, JournalError, UsageError
from hdock.core.metadata import Authorization, Engagement, Kind, Loaded
from hdock.core.safe_text import shown

# Enough for the ID of an image, to be copied from the message.
_MAX_ORIGINAL = 100

# The name of each field in the file, and where it is in an `Engagement`.
_EDITABLE = {
    "client": "client",
    "description": "description",
    "dates.start": "start",
    "dates.expected_end": "expected_end",
    "authorization.document": "authorization.document",
    "authorization.sha256": "authorization.sha256",
    "authorization.signer": "authorization.signer",
    "authorization.emergency_contact": "authorization.emergency_contact",
    "source.ips": "source_ips",
    "source.macs": "source_macs",
}
# Only hdock changes these. The version and the ID are missing: only one value of them is valid.
_PROTECTED = {
    "type": "kind",
    "dates.created": "created_at",
    "dates.closed": "closed_at",
    "image.tag": "image_tag",
    "image.id": "image_id",
    "image.base_digest": "base_digest",
    "image.modes": "modes",
    "image.built_at": "image_built_at",
    "status": "status",
}


@dataclass(frozen=True)
class Current:
    """`engagement.yaml` as it was read. What is saved later has to start from it."""

    workspace: Path
    loaded: Loaded

    @property
    def file(self) -> Path:
        return self.workspace / metadata.FILE_NAME

    @property
    def content(self) -> bytes:
        return self.loaded.content

    @property
    def engagement(self) -> Engagement:
        """Raises `HdockError` if the file is damaged: then it can only be edited as text."""
        found = self.loaded.engagement
        if found is None:
            raise HdockError(
                "{} is damaged:\n{}\nFix it with: {} edit {}".format(
                    self.file, self.loaded.report.listing, APP_NAME, self.workspace.name
                )
            )
        return found


@dataclass(frozen=True)
class DocumentChange:
    """The signed document that an audit had and the one it has now, which may be the same."""

    before: Authorization
    after: Authorization
    warning: str | None = None


class Draft:
    """The copy. It can be edited as many times as needed before saving it."""

    def __init__(self, copy: Path, current: Current) -> None:
        self._copy = copy
        self._current = current

    def edit(self) -> None:
        """Opens it in the user's editor and waits. Raises `HdockError` if the editor fails."""
        host.open_editor(self._copy)

    def check(self) -> Loaded:
        """Reads what the editor left."""
        loaded = metadata.load(self._copy.parent, self._current.workspace.name)
        return _with_protection(self._current, loaded)

    def differences(self, content: bytes) -> tuple[str, ...]:
        """Compared with the file. Empty if nothing has changed."""
        return documents.differences(self._current.content, content)

    def save(self, content: bytes) -> str | None:
        return save(self._current, content)


def read(engagement_id: str) -> Current:
    """Raises `HdockError` if there is no file to change. It may be damaged."""
    workspace = inventory.workspace_path(engagement_id)
    current = Current(workspace, metadata.load(workspace))
    if current.loaded.content is None:
        raise HdockError(
            "Cannot edit {}: {}".format(current.file, current.loaded.report.problems[0])
        )
    return current


@contextmanager
def open_draft(engagement_id: str) -> Iterator[Draft]:
    """The copy is deleted on leaving, whatever happens."""
    current = read(engagement_id)
    with drafts.private_copy(metadata.FILE_NAME, current.content) as copy:
        yield Draft(copy, current)


def save(current: Current, content: bytes) -> str | None:
    """Replaces the file and records the details that change. Something may be missing in it.

    Raises `HdockError` if there is any mistake, or if the file is no longer the one that was read.
    Returns a warning if part of the logs was missing.
    """
    loaded = _with_protection(current, metadata.check(content, current.workspace.name))
    if loaded.has_mistakes:
        raise HdockError(
            "Cannot save {} until this is fixed:\n{}".format(current.file, loaded.report.listing)
        )
    drafts.check_untouched(current.file, current.content)
    changes = _changes(current.loaded.readable, loaded.engagement)
    if not changes:
        # Only comments, or fields that hdock does not know.
        documents.write_bytes(current.file, content)
        return None
    detail: dict[str, Any] = {"changes": changes}
    if current.loaded.engagement is None:
        # What could not be read is recorded as if there had been nothing.
        detail["damaged"] = True
    lost = journal.restore(current.workspace)
    documents.write_bytes(current.file, content)
    try:
        journal.record(current.workspace, "edit", "ok", detail)
    except JournalError as error:
        raise JournalError(
            "The details were saved, but the change was not logged.\n" + str(error)
        ) from error
    return lost


def set_document(engagement_id: str, file: Path) -> DocumentChange:
    """Changes only which document authorizes an audit. The document is not copied."""
    current = read(engagement_id)
    engagement = current.engagement
    if engagement.kind != Kind.AUDIT:
        raise UsageError(
            "{} is a lab, and only audits have an authorization.".format(engagement_id)
        )
    found = metadata.identify_document(file)
    before = engagement.authorization
    after = replace(before, document=found.document, sha256=found.sha256)
    if after == before:
        return DocumentChange(before, after)
    changed = replace(engagement, authorization=after)
    warning = save(current, metadata.rewritten(current.content, changed))
    return DocumentChange(before, after, warning)


def _with_protection(current: Current, loaded: Loaded) -> Loaded:
    """The same, with a mistake for each field that only hdock can change.

    One that could not be read before is not compared: that is how a damaged file is fixed.
    """
    before = current.loaded
    if before.readable is None or loaded.readable is None:
        return loaded
    has_mistakes = loaded.has_mistakes
    for field, place in _PROTECTED.items():
        original = attrgetter(place)(before.readable)
        if before.report.affects(field) or attrgetter(place)(loaded.readable) == original:
            continue
        loaded.report.problem(field, _why_protected(original))
        has_mistakes = True
    return replace(loaded, has_mistakes=has_mistakes)


def _why_protected(original: Any) -> str:
    text = "is only changed by {}. ".format(APP_NAME)
    if original is None:
        return text + "It has to be empty"
    if isinstance(original, tuple):
        return text + "It was [{}]".format(", ".join(original))
    if isinstance(original, date):
        original = original.isoformat()
    return text + "It was {}".format(shown(str(original), _MAX_ORIGINAL))


def _changes(before: Engagement | None, after: Engagement) -> dict[str, dict[str, Any]]:
    """What the log says: each field that changes, with its previous value and the new one.

    The protected ones are only there if they could not be read before.
    """
    found = {}
    for field, place in (_EDITABLE | _PROTECTED).items():
        previous = None
        if before is not None:
            previous = attrgetter(place)(before)
        now = attrgetter(place)(after)
        if previous != now:
            found[field] = {"before": _to_json(previous), "after": _to_json(now)}
    return found


def _to_json(value: Any) -> Any:
    # A datetime is a date too.
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, tuple):
        return list(value)
    return value
