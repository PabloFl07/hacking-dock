"""The versions of `scope.yaml` that are recorded, to know which one applied at any moment.

Each one has a copy in `logs/scope/` and a line in `logs/management.log`.
"""

import difflib
import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hdock.core import confined, journal
from hdock.core.errors import HdockError
from hdock.core.safe_text import printable

_DIRECTORY = "logs/scope"
_SHA256 = re.compile(r"[0-9a-f]{64}")
_MAX_SIZE = 1_000_000


@dataclass(frozen=True)
class Change:
    """A scope that is not the version recorded last.

    `previous` is the SHA-256 of that version, None if there is none, and `before` its contents,
    None if there is no copy. Nobody has to give a reason until the engagement is started for the
    first time: nothing could be tested before.
    """

    previous: str | None
    sha256: str
    before: bytes | None
    content: bytes
    needs_reason: bool

    @property
    def description(self) -> str:
        """What has happened, to say it before asking for the reason."""
        if self.previous is None:
            return "no version of the scope is recorded: the log was deleted or damaged"
        return "the scope was changed by hand, and the change is not recorded"

    @property
    def lines(self) -> tuple[str, ...]:
        """The differences, or the whole scope without a copy to compare it with. Safe to show."""
        current = _lines(self.content)
        if self.before is None:
            return tuple(current)
        found = difflib.unified_diff(_lines(self.before), current, "before", "now", lineterm="")
        return tuple(found)


def find_change(workspace: Path, content: bytes) -> Change | None:
    """None if that scope is the version recorded last."""
    previous = None
    started = False
    for entry in journal.entries(workspace):
        if entry.get("result") != "ok":
            continue
        if entry.get("action") == "start":
            started = True
        elif entry.get("action") == "scope":
            previous = _recorded(entry) or previous
        elif entry.get("action") == journal.RESTORED and _lost_log(entry):
            # It may have been started before: the log can no longer tell.
            started = True
    digest = _digest(content)
    if previous == digest:
        return None
    before = None
    if previous is not None:
        before = _copy(workspace, previous)
    # Without any version, the log is not whole: it cannot tell whether it was started.
    return Change(previous, digest, before, content, needs_reason=started or previous is None)


def keep(workspace: Path, content: bytes) -> str:
    """Stores a copy and returns its SHA-256. It is not recorded until `record` is called."""
    digest = _digest(content)
    confined.replace(workspace, _name(digest), content)
    return digest


def record(workspace: Path, previous: str | None, digest: str, reason: str | None) -> None:
    journal.record(workspace, "scope", "ok", detail(previous, digest, reason))


def keep_and_record(workspace: Path, change: Change, reason: str | None) -> None:
    """For a scope that is already in its place."""
    keep(workspace, change.content)
    record(workspace, change.previous, change.sha256, reason)


def detail(previous: str | None, digest: str, reason: str | None) -> dict[str, Any]:
    """What the log says of a version."""
    return {"previous": previous, "sha256": digest, "reason": reason}


def _recorded(entry: dict[str, Any]) -> str | None:
    """The SHA-256 in a line of the log, which the container can write to."""
    digest = _detail_of(entry).get("sha256")
    if not isinstance(digest, str) or _SHA256.fullmatch(digest) is None:
        return None
    return digest


def _lost_log(entry: dict[str, Any]) -> bool:
    """Whether the lines before that one are gone, and not only other files."""
    missing = _detail_of(entry).get("missing")
    return isinstance(missing, list) and journal.MANAGEMENT_LOG in missing


def _detail_of(entry: dict[str, Any]) -> dict[str, Any]:
    found = entry.get("detail")
    if isinstance(found, dict):
        return found
    return {}


def _copy(workspace: Path, digest: str) -> bytes | None:
    """None if it is missing or is no longer what was stored."""
    try:
        content = confined.read(workspace, _name(digest), _MAX_SIZE)
    except HdockError:
        return None
    if content is None or _digest(content) != digest:
        return None
    return content


def _name(digest: str) -> str:
    return "{}/{}.yaml".format(_DIRECTORY, digest)


def _digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _lines(content: bytes) -> list[str]:
    text = content.decode("utf-8", errors="replace")
    return [printable(line) for line in text.removesuffix("\n").split("\n")]
