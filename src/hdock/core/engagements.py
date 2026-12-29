"""What is done with an engagement: start it, work in it, stop it and delete its container."""

import secrets
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from hdock import constants
from hdock.core import (
    clock,
    containers,
    images,
    inventory,
    journal,
    paths,
    podman,
    readiness,
    scope_versions,
)
from hdock.core.containers import Container
from hdock.core.errors import HdockError, JournalError, PodmanError
from hdock.core.inventory import Found
from hdock.core.metadata import Engagement
from hdock.core.readiness import NotReadyError, UnrecordedScopeError

_DEFAULT_TERMINAL = "xterm-256color"


@dataclass(frozen=True)
class ActionResult:
    """`changed` is False if it was already as requested."""

    changed: bool
    warning: str | None = None


@dataclass(frozen=True)
class ShellResult:
    """`running` is False if the container is no longer running when the shell ends."""

    running: bool
    warning: str | None = None


def start(engagement_id: str) -> ActionResult:
    """Starts the container, if both files of the engagement are complete and valid.

    If they are not, it raises `NotReadyError`.

    If there is no container, it creates another one like the first, with the same image. Without
    that image it raises `HdockError`.

    Raises `UnrecordedScopeError` if the scope was changed by hand since it was last recorded, or
    if the log has no version of it.
    Before the first start there is nothing to explain, and it is recorded without a reason.
    Outside the dates of the engagement it only warns.
    """
    result, _ = _start(engagement_id)
    return result


def _start(engagement_id: str) -> tuple[ActionResult, dict[str, Any]]:
    """The result, and what the log has to say about the moment it is done."""
    found = inventory.find(engagement_id)
    found.check_workspace()
    validation = readiness.check_files(found.path)
    if validation.problems:
        raise NotReadyError(engagement_id, validation)
    engagement = validation.engagement
    _check_container(found, engagement)
    change = scope_versions.find_change(found.path, validation.scope_content)
    if change is not None and change.needs_reason:
        raise UnrecordedScopeError(engagement_id, change)
    # Even if there is nothing to log here: the shell needs its directory.
    lost = journal.restore(found.path)
    if change is not None:
        scope_versions.keep_and_record(found.path, change, None)
    if found.container is None:
        lost = _joined(lost, _recreate(found, engagement))
        found = inventory.find(engagement_id)
    warning, detail = readiness.check_dates(engagement)
    warning = _joined(warning, lost)
    if found.container.is_running:
        return ActionResult(changed=False, warning=warning), detail
    try:
        result = _perform(found, "start", podman.start_container, detail)
    except PodmanError as error:
        if lost is None:
            raise
        raise PodmanError("{}\n{}".format(error, lost)) from error
    return replace(result, warning=_joined(warning, result.warning)), detail


def _check_container(found: Found, engagement: Engagement) -> None:
    """Raises `HdockError` if its container cannot be started or, without one, created again."""
    if found.container is None:
        _check_image(engagement)
    elif not found.matches:
        raise HdockError(
            "{}\nIt will not be started, to avoid working on another engagement's data. Put its "
            "original directory back at {}, or delete the container with: {} rm {}".format(
                found.mismatch, found.path, constants.APP_NAME, found.id
            )
        )
    else:
        containers.check_mount(found.container, found.path)


def _check_image(engagement: Engagement) -> None:
    """Raises `HdockError` if a container like the first one cannot be created again."""
    if not images.is_available(engagement.image_id):
        raise HdockError(
            "Engagement {} has no container, and its image no longer exists: {} ({}).\n"
            "Without that image it cannot be used again. Its files are kept, and you can save "
            "them with: {} archive {}".format(
                engagement.id,
                engagement.image_tag,
                engagement.image_id,
                constants.APP_NAME,
                engagement.id,
            )
        )


def _recreate(found: Found, engagement: Engagement) -> str:
    """Creates another container like the first one, stopped. Returns a warning for the user."""
    settings = containers.mountable_settings()
    paths.ensure_base_dirs()
    try:
        with containers.discarded_on_failure() as id_file:
            containers.create(engagement, found.marker, found.path, settings.shared_dir, id_file)
    except PodmanError as error:
        journal.record_failed(found.path, "recreate", error)
        raise
    detail = {"image": engagement.image_tag, "image_id": engagement.image_id}
    lost = journal.record_done(found.path, "recreate", detail)
    warning = (
        "{}: it had no container, so there is a new one with the same image. What was in the "
        "previous one outside {} is lost.".format(engagement.id, constants.WORKSPACE_TARGET)
    )
    return _joined(warning, lost)


def stop(engagement_id: str) -> ActionResult:
    """Stops the container and closes any open sessions."""
    found = inventory.find(engagement_id)
    if found.container is None:
        raise HdockError(
            "Engagement {0} has no container, so there is nothing to stop. Its workspace is kept. "
            "To create the container again, use: {1} start {0}".format(
                engagement_id, constants.APP_NAME
            )
        )
    if found.container.is_stopped:
        return ActionResult(changed=False)
    return _perform(found, "stop", podman.stop_container)


def remove_container(engagement_id: str) -> ActionResult:
    """Deletes the container. The workspace is never touched."""
    found = inventory.find(engagement_id)
    if found.container is None:
        return ActionResult(changed=False)
    return _perform(found, "rm", podman.remove_container)


def discard_container(engagement_id: str) -> None:
    """Deletes the container, if any, without logging it in the workspace, which goes next."""
    container = inventory.find(engagement_id).container
    if container is not None:
        podman.remove_container(container.id)


def open_shell(
    engagement_id: str,
    terminal: str,
    color_support: str,
    on_ready: Callable[[ActionResult], None],
) -> ShellResult:
    """Opens zsh in the user's terminal and waits for it to finish.

    `terminal` and `color_support` are the host's `TERM` and `COLORTERM`, empty if not set.
    `on_ready` is called before opening it, with the result of starting the container.
    """
    result, dates = _start(engagement_id)
    on_ready(result)
    found = inventory.find(engagement_id)
    if not found.matches:
        raise HdockError("Engagement {} changed while it was being opened.".format(engagement_id))

    session = _new_session()
    environment = {constants.APP_NAME.upper() + "_SESSION": session}
    environment["TERM"] = _supported_terminal(found.path, found.container, terminal)
    if color_support:
        environment["COLORTERM"] = color_support

    detail = {"session": session}
    try:
        journal.record(found.path, "shell_open", "ok", {**detail, **dates})
    except JournalError as error:
        raise JournalError(
            "The shell was not opened, because it would not be logged.\n" + str(error)
        ) from error
    podman.open_shell(found.container.id, environment)
    lost = journal.record_done(found.path, "shell_close", detail)

    container = containers.find(engagement_id)
    return ShellResult(running=container is not None and container.is_running, warning=lost)


def _new_session() -> str:
    """Same format as the one `logging.zsh` generates when it is not given any."""
    return clock.now().strftime("%Y%m%dT%H%M%S") + "-" + secrets.token_hex(2)


def _supported_terminal(workspace: Path, container: Container, terminal: str) -> str:
    """The host's `TERM`, or a common one if the container does not know it.

    It also checks that the container can be entered: later on, the exit code does not tell.
    """
    if not terminal:
        terminal = _DEFAULT_TERMINAL
    try:
        if podman.knows_terminal(container.id, terminal):
            return terminal
    except PodmanError as error:
        journal.record_failed(workspace, "shell_open", error)
        raise
    return _DEFAULT_TERMINAL


def _perform(
    found: Found,
    action: str,
    operation: Callable[[str], None],
    detail: dict[str, Any] | None = None,
) -> ActionResult:
    """Runs an action on the container and logs it, even if it fails.

    Writes to the workspace only if it is the container's own.
    """
    try:
        operation(found.container.id)
    except PodmanError as error:
        if found.matches:
            journal.record_failed(found.path, action, error)
        raise
    if not found.matches:
        reason = "The workspace is missing"
        if found.marker is not None or found.foreign is not None:
            reason = "The directory {} is not the container's".format(found.path)
        return ActionResult(changed=True, warning="{}: the action is not logged.".format(reason))
    lost = journal.record_done(found.path, action, detail or {})
    return ActionResult(changed=True, warning=lost)


def _joined(*warnings: str | None) -> str | None:
    found = [warning for warning in warnings if warning is not None]
    return "\n".join(found) or None
