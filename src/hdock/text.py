"""What the CLI and the TUI write in the same way: dates, sizes, scopes, warnings..."""

from datetime import timedelta

from hdock.constants import APP_NAME
from hdock.core.engagements import ActionResult
from hdock.core.images import Image
from hdock.core.inventory import EngagementStatus, ForeignDir
from hdock.core.readiness import Validation
from hdock.core.safe_text import printable
from hdock.core.scope import Scope, Target, Window
from hdock.core.scope_versions import Change
from hdock.core.workspaces import Archive, Leftover

DATE_FORMAT = "%Y-%m-%d %H:%M"


def ago(elapsed: timedelta | None) -> str:
    if elapsed is None:
        return "-"
    minutes = int(elapsed.total_seconds() // 60)
    for size, singular, plural in ((1440, "day", "days"), (60, "hour", "hours")):
        count = minutes // size
        if count == 1:
            return "1 {} ago".format(singular)
        if count > 1:
            return "{} {} ago".format(count, plural)
    return "less than 1 hour ago"


def file_size(size: int) -> str:
    for unit, name in ((10**9, "GB"), (10**6, "MB"), (10**3, "KB")):
        if size >= unit:
            return "{:.1f} {}".format(size / unit, name)
    return "{} B".format(size)


def image_size(image: Image) -> str:
    return "{:.0f} MB".format(image.size / 1_000_000)


def modes_text(modes: tuple[str, ...]) -> str:
    return ",".join(modes) or "-"


def kind_text(status: EngagementStatus) -> str:
    """Whether it is a lab or an audit."""
    if status.engagement is None:
        return "-"
    return status.engagement.kind.value


def not_ready_text(validation: Validation) -> str | None:
    """How much there is to do before starting it. None if nothing."""
    count = len(validation.problems)
    if count == 0:
        return None
    noun = "things"
    if count == 1:
        noun = "thing"
    verb = "missing"
    if validation.has_mistakes:
        verb = "to fix"
    return "{} {} {}".format(count, noun, verb)


def ready_lines(engagement_id: str, result: ActionResult) -> list[str]:
    """What to say before a shell takes the terminal."""
    lines = []
    if result.changed:
        lines.append("{}: running".format(engagement_id))
    if result.warning is not None:
        lines.append("Warning: " + result.warning)
    return lines


def foreign_warning(foreign: ForeignDir) -> str:
    return "{} is not an {} workspace ({}), so it is ignored.".format(
        foreign.path.name, APP_NAME, foreign.reason
    )


def leftover_warning(leftover: Leftover) -> str:
    return (
        "{} was left behind by an interrupted {}, and may hold data of a client. "
        "Review it with: {} prune".format(leftover.path, leftover.origin, APP_NAME)
    )


def archive_lines(archive: Archive) -> list[str]:
    return ["Archive: " + str(archive.path), "SHA-256: " + archive.sha256]


def archive_warnings(archive: Archive) -> list[str]:
    """What the user has to know of a zip that was just created."""
    warnings = ["the archive is not encrypted."]
    if archive.skipped:
        warnings.append(
            "a zip cannot hold these items, so they are not in it: " + ", ".join(archive.skipped)
        )
    if archive.renamed:
        warnings.append(
            "a zip cannot hold these names, so they are written like this: "
            + ", ".join(archive.renamed)
        )
    return warnings


def change_heading(change: Change) -> str:
    """What the lines of a change of the scope are."""
    if change.previous is None:
        return "No version of the scope is recorded. This is the scope now:"
    if change.before is None:
        return "There is no copy of the previous version to compare it with. This is all of it:"
    return "This is what changes, from the version recorded last:"


def scope_lines(scope: Scope) -> list[str]:
    """The whole scope, to read it. Safe to show, although the container can write to the file."""
    lines = ["Targets:", *_target_lines(scope.targets)]
    lines += ["Excluded:", *_target_lines(scope.excluded)]
    lines += ["Window:", "  " + _window(scope.window)]
    lines += ["Restrictions:", *("  " + printable(text) for text in scope.restrictions)]
    if not scope.restrictions:
        lines.append("  -")
    return lines


def _target_lines(targets: tuple[Target, ...]) -> list[str]:
    if not targets:
        return ["  -"]
    width = max(len(printable(target.value)) for target in targets)
    lines = []
    for target in targets:
        cells = [target.type.value.ljust(6), printable(target.value).ljust(width)]
        cells += [printable(text) for text in (target.mac, target.note) if text is not None]
        lines.append("  " + "  ".join(cells).rstrip())
    return lines


def _window(window: Window) -> str:
    """Whatever is missing is left out."""
    parts = []
    if window.days:
        parts.append(", ".join(window.days))
    if window.hours is not None:
        parts.append(window.hours)
    if window.timezone is not None:
        parts.append(window.timezone)
    return "  ".join(parts) or "-"
