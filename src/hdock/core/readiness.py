"""Whether an engagement can be started: its two files, its dates and its recorded scope."""

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from hdock.constants import APP_NAME
from hdock.core import clock, inventory, journal, metadata, scope, scope_versions
from hdock.core.documents import Problem
from hdock.core.errors import HdockError, UsageError
from hdock.core.inventory import Found
from hdock.core.metadata import Engagement, Kind
from hdock.core.scope import Checked, Scope
from hdock.core.scope_versions import Change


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
                APP_NAME, engagement_id, change.description
            )
        )
        self.change = change


def validate(engagement_id: str) -> Validation:
    """Checks `engagement.yaml` and `scope.yaml`. Returns every problem, not only the first.

    Raises `HdockError` if there is no workspace.
    """
    return check_files(inventory.find(engagement_id))


def check_files(found: Found) -> Validation:
    """The same, with an engagement that has already been looked for."""
    found.check_workspace()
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


def check_dates(engagement: Engagement) -> tuple[str | None, dict[str, Any]]:
    """A warning, and the detail for the log, if today is not a day of the engagement."""
    today = clock.now().date()
    if engagement.start is not None and today < engagement.start:
        text = "it does not begin until {}".format(engagement.start)
    elif engagement.expected_end is not None and today > engagement.expected_end:
        text = "it was expected to end on {}".format(engagement.expected_end)
    else:
        return None, {}
    dates = "{}/{}".format(engagement.start, engagement.expected_end)
    return "{}: {}.".format(engagement.id, text), {"outside_dates": dates}


def scope_status(engagement_id: str) -> ScopeStatus:
    """What the scope says, and whether it is recorded. Changes nothing.

    Raises `HdockError` if there is no workspace.
    """
    found = inventory.find(engagement_id)
    found.check_workspace()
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
        raise HdockError(
            "Cannot record {} until this is fixed:\n{}".format(
                status.file, status.checked.report.listing
            )
        )
    change = status.change
    if expected is not None and (change is None or change.sha256 != expected):
        raise HdockError("{} has changed again. Repeat the command.".format(status.file))
    if change is None:
        return status
    reason = (reason or "").strip() or None
    if reason is None and change.needs_reason:
        raise UsageError("Say why the scope changed: the reason cannot be empty.")
    workspace = status.file.parent
    lost = journal.restore(workspace)
    scope_versions.keep_and_record(workspace, change, reason)
    return replace(status, warning=lost)
