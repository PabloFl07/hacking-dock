"""Log of the CLI's actions, in JSON Lines."""

import json
import os
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any

from hdock.core.errors import JournalError

ACTIONS = frozenset({"create", "start", "stop", "shell_open", "shell_close", "rm"})
RESULTS = frozenset({"ok", "error"})
WORKSPACE_ACTIONS = frozenset({"archive", "delete"})


def record(workspace: Path, action: str, result: str, detail: dict[str, Any]) -> None:
    """Adds a line to `logs/management.log`. Does not create the directory if it is missing."""
    if action not in ACTIONS:
        raise ValueError("Unknown action: {}".format(action))
    if result not in RESULTS:
        raise ValueError("Unknown result: {}".format(result))

    _append(workspace / "logs" / "management.log", action, result, {"detail": detail})


def record_workspace(
    file: Path, action: str, result: str, engagement_id: str, detail: dict[str, Any]
) -> None:
    """Records in `file` what was done to a workspace. Outlives the workspace itself."""
    if action not in WORKSPACE_ACTIONS:
        raise ValueError("Unknown action: {}".format(action))
    if result not in RESULTS:
        raise ValueError("Unknown result: {}".format(result))
    _append(file, action, result, {"id": engagement_id, "detail": detail}, private=True)


def _append(
    file: Path, action: str, result: str, fields: dict[str, Any], private: bool = False
) -> None:
    entry = {"ts": _now().isoformat(timespec="seconds"), "action": action, "result": result}
    entry.update(fields)
    line = json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n"
    mode = 0o666
    if private:
        mode = 0o600
    try:
        with open(file, "a", encoding="utf-8", opener=partial(os.open, mode=mode)) as log:
            log.write(line)
    except OSError as error:
        raise JournalError("Cannot write to the log {}: {}".format(file, error.strerror)) from error


def _now() -> datetime:
    """Local time with its time zone."""
    return datetime.now().astimezone()
