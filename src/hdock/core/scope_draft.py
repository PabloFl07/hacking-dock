"""Editing `scope.yaml` on a private copy, which only replaces it once it is right."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from hdock.constants import APP_NAME
from hdock.core import documents, engagements, host, journal, paths, scope, scope_versions
from hdock.core.errors import HdockError, JournalError
from hdock.core.scope import Checked
from hdock.core.scope_versions import Change


class Draft:
    """The copy. It can be edited as many times as needed before saving it."""

    def __init__(self, directory: Path, target: Path, original: bytes, audit: bool) -> None:
        self._directory = directory
        self._target = target
        self._original = original
        self._audit = audit

    def edit(self) -> None:
        """Opens it in the user's editor and waits. Raises `HdockError` if the editor fails."""
        host.open_editor(self._directory / scope.FILE_NAME)

    def check(self) -> Checked:
        """Reads what the editor left."""
        return scope.load(self._directory, self._audit)

    def change(self, content: bytes) -> Change | None:
        """Compared with the version recorded last, not with the file."""
        return scope_versions.find_change(self._target.parent, content)

    def is_modified(self, content: bytes) -> bool:
        """Whether it is different from the file."""
        return content != self._original

    def save(self, content: bytes, change: Change | None, reason: str | None) -> str | None:
        """Replaces the file and records it. Without `change`, that version already was.

        Returns a warning if part of the logs was missing.
        """
        workspace = self._target.parent
        if documents.read_bytes(self._target) != self._original:
            raise HdockError("{} was changed meanwhile, so nothing was saved.".format(self._target))
        if change is None:
            documents.write_bytes(self._target, content)
            return None
        lost = journal.restore(workspace)
        scope_versions.keep(workspace, content)
        documents.write_bytes(self._target, content)
        # Last: if it fails, the next start notices that the file is not the recorded version.
        try:
            scope_versions.record(workspace, change.previous, change.sha256, reason)
        except JournalError as error:
            raise JournalError(
                "The scope was saved, but it was not logged. You will be asked about it on "
                "starting.\n" + str(error)
            ) from error
        return lost


@contextmanager
def open_draft(engagement_id: str) -> Iterator[Draft]:
    """The copy is deleted on leaving, whatever happens."""
    status = engagements.scope_status(engagement_id)
    if status.checked.content is None:
        raise HdockError(
            "Cannot edit {}: {}".format(status.file, status.checked.report.problems[0])
        )
    # In memory, and out of reach of the container.
    with TemporaryDirectory(prefix=APP_NAME + "-scope-", dir=paths.runtime_dir()) as name:
        directory = Path(name)
        documents.write_bytes(directory / scope.FILE_NAME, status.checked.content)
        yield Draft(directory, status.file, status.checked.content, status.audit)
