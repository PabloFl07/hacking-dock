"""How dates, sizes and scopes are written. Shared by the CLI and the TUI."""

from datetime import timedelta

from hdock.core.images import Image
from hdock.core.safe_text import printable
from hdock.core.scope import Scope, Target, Window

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
