"""The parts of a URL that say what it reaches, to know whether one is inside another.

Nothing is requested or resolved: it only reads the text.
"""

import re
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

_DEFAULT_PORTS = {"http": 80, "https": 443}
_SCHEME = re.compile(r"[a-z][a-z0-9+.-]*", re.IGNORECASE)
# Browsers and other programs do not agree on which host is reached with these.
_AMBIGUOUS = re.compile(r"[\s\\\x00-\x1f\x7f]")
_WITHOUT_SCHEME = re.compile(
    r"/*([^/?#@]*@)?(?P<host>\[[^\]/]*\]|[^/?#:@]*)(?P<port>:[0-9]+)?(?P<rest>[/?#].*)?"
)


@dataclass(frozen=True)
class Url:
    """`host` is as it was written, in lowercase and without brackets.

    `path` has its segments decoded, and `port` is None if the scheme has no default one.
    """

    scheme: str
    host: str
    port: int | None
    path: tuple[str, ...]
    query: str

    def covers(self, other: "Url") -> bool:
        """Whether the other one is the same or hangs from this one. Does not look at the host."""
        if (self.scheme, self.port) != (other.scheme, other.port):
            return False
        if self.query:
            return (self.path, self.query) == (other.path, other.query)
        return other.path[: len(self.path)] == self.path


def is_url(value: str) -> bool:
    """Whether it was meant as a URL. It may still be wrong."""
    return "://" in value


def parse(value: str) -> Url | None:
    """None if it is not a URL with a host. Whether the host is valid is not checked."""
    if _AMBIGUOUS.search(value) is not None:
        return None
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        return None
    if _SCHEME.fullmatch(parts.scheme) is None or not parts.hostname or port == 0:
        return None
    if port is None:
        port = _DEFAULT_PORTS.get(parts.scheme)
    return Url(parts.scheme, parts.hostname, port, _segments(parts.path), parts.query)


def split_address(value: str) -> tuple[str, bool, bool] | None:
    """For a text without a scheme: what would be its host, and whether a port and a path follow.

    Only its first word counts: the rest may be a comment.
    """
    words = value.split()
    if not words:
        return None
    found = _WITHOUT_SCHEME.fullmatch(words[0])
    if found is None:
        return None
    host = found["host"].removeprefix("[").removesuffix("]")
    return host, found["port"] is not None, found["rest"] is not None


def _segments(path: str) -> tuple[str, ...]:
    """Without the empty ones, and with `.` and `..` resolved."""
    segments = []
    for part in path.split("/"):
        # After splitting: an encoded slash does not separate anything.
        segment = unquote(part, errors="surrogateescape")
        if segment == "..":
            del segments[-1:]
        elif segment not in ("", "."):
            segments.append(segment)
    return tuple(segments)
