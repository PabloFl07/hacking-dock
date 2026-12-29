"""Log of the CLI's actions, in JSON Lines."""

import json
import os
from functools import partial
from pathlib import Path, PurePath
from typing import Any

import hdock
from hdock.core import clock, confined, paths
from hdock.core.errors import HdockError, JournalError, PodmanError

RESTORED = "logs_restored"
ACTIONS = frozenset(
    {
        "create",
        "recreate",
        "start",
        "stop",
        "shell_open",
        "shell_close",
        "rm",
        "scope",
        "edit",
        RESTORED,
    }
)
RESULTS = frozenset({"ok", "error"})
WORKSPACE_ACTIONS = frozenset({"archive", "delete"})
# Without a later line, what was started was interrupted.
WORKSPACE_RESULTS = RESULTS | {"started"}

# In order: each directory comes after the one that contains it.
DIRECTORIES = ("logs", "logs/history", "logs/scope")
MANAGEMENT_LOG = "logs/management.log"
# Hundreds of thousands of actions: it only avoids filling the memory.
_MAX_SIZE = 100_000_000


def record(workspace: Path, action: str, result: str, detail: dict[str, Any]) -> None:
    """Adds a line to `logs/management.log`. Does not create the directory if it is missing."""
    if action not in ACTIONS:
        raise ValueError("Unknown action: {}".format(action))
    if result not in RESULTS:
        raise ValueError("Unknown result: {}".format(result))

    fields = {"operator": paths.operator(), "version": hdock.version(), "detail": detail}
    line = _line(action, result, fields)
    try:
        confined.append(workspace, MANAGEMENT_LOG, line)
    except HdockError as error:
        raise JournalError(
            "Cannot write to the log {}. {}".format(workspace / MANAGEMENT_LOG, error)
        ) from error


def record_done(workspace: Path, action: str, detail: dict[str, Any]) -> str | None:
    """Records something that is already done. Returns a warning if part of the logs was missing."""
    try:
        lost = restore(workspace)
        record(workspace, action, "ok", detail)
    except JournalError as error:
        raise JournalError(
            "The action {} was done, but it was not logged.\n{}".format(action, error)
        ) from error
    return lost


def record_failed(workspace: Path, action: str, failure: PodmanError) -> None:
    """Raises `PodmanError` if there is something to add to the failure."""
    try:
        lost = restore(workspace)
        record(workspace, action, "error", {"error": str(failure)})
    except JournalError as error:
        raise PodmanError(
            "{}\nIn addition, the failure was not logged: {}".format(failure, error)
        ) from failure
    if lost is not None:
        raise PodmanError("{}\n{}".format(failure, lost)) from failure


def restore(workspace: Path) -> str | None:
    """Creates again what is missing in `logs/`, and records it before anything else.

    From the container, everything there can be deleted. Returns a warning for the user, or None
    if nothing was missing. A log that was emptied or cut is not noticed.
    """
    try:
        missing = [name for name in DIRECTORIES if confined.make_directory(workspace, name)]
        if not confined.exists(workspace, MANAGEMENT_LOG):
            missing.append(MANAGEMENT_LOG)
    except HdockError as error:
        raise JournalError("Cannot use the logs. {}".format(error)) from error
    if not missing:
        return None
    record(workspace, RESTORED, "ok", {"missing": missing})
    # Without what was inside another one that is already there.
    outermost = [name for name in missing if str(PurePath(name).parent) not in missing]
    return (
        "{}: part of the logs was missing and is created again, but what it held is lost: "
        "{}.".format(workspace.name, ", ".join(outermost))
    )


def entries(workspace: Path) -> list[dict[str, Any]]:
    """The lines of `logs/management.log`, without those that cannot be understood.

    Empty if the log is missing: reading it does not create it.
    """
    try:
        content = confined.read(workspace, MANAGEMENT_LOG, _MAX_SIZE)
    except HdockError as error:
        raise JournalError(
            "Cannot read the log {}. {}".format(workspace / MANAGEMENT_LOG, error)
        ) from error
    return _parse(content or b"")


def workspace_entries(file: Path) -> list[dict[str, Any]]:
    """The same with the lines that `record_workspace` adds to `file`."""
    try:
        return _parse(file.read_bytes())
    except FileNotFoundError:
        return []
    except OSError as error:
        raise JournalError("Cannot read the log {}: {}".format(file, error.strerror)) from error


def _parse(content: bytes) -> list[dict[str, Any]]:
    found = []
    for line in content.splitlines():
        try:
            entry = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(entry, dict):
            found.append(entry)
    return found


def record_workspace(
    file: Path, action: str, result: str, engagement_id: str, detail: dict[str, Any]
) -> None:
    """Records in `file` what was done to a workspace. Outlives the workspace itself."""
    if action not in WORKSPACE_ACTIONS:
        raise ValueError("Unknown action: {}".format(action))
    if result not in WORKSPACE_RESULTS:
        raise ValueError("Unknown result: {}".format(result))
    line = _line(action, result, {"id": engagement_id, "detail": detail})
    try:
        with open(file, "ab", opener=partial(os.open, mode=0o600)) as log:
            log.write(line)
    except OSError as error:
        raise JournalError("Cannot write to the log {}: {}".format(file, error.strerror)) from error


def _line(action: str, result: str, fields: dict[str, Any]) -> bytes:
    entry = {"ts": clock.now().isoformat(timespec="seconds"), "action": action, "result": result}
    entry.update(fields)
    text = json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n"
    # An argument that is not UTF-8 has pieces that cannot be encoded. This is how JSON does it.
    return text.encode("utf-8", errors="backslashreplace")
