"""The present, in one place, so that the tests can fix it."""

from datetime import datetime


def now() -> datetime:
    """Local time with its time zone."""
    return datetime.now().astimezone()
