"""How dates and sizes are written. Shared by the CLI and the TUI, so that both show the same."""

from datetime import timedelta

from hdock.core.images import Image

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
