"""The actions under way: each one has its own thread, and outlives the interface."""

import asyncio
import threading
from collections.abc import Callable
from contextvars import copy_context
from dataclasses import dataclass, field

from hdock.core.engagements import ActionResult
from hdock.core.errors import HdockError, unexpected
from hdock.core.workspaces import Archive
from hdock.tui import terminal


# Without `eq`: two of them are never the same one, even with the same data.
@dataclass(eq=False)
class Action:
    """Something that is being done with an engagement. Its thread writes how it ends."""

    engagement_id: str
    # Such as "stopping".
    name: str
    operation: Callable[[str], ActionResult | Archive]
    # Tells the user how it ended.
    report: Callable[["Action"], None]
    result: ActionResult | Archive | None = None
    error: HdockError | None = None
    ended: threading.Event = field(default_factory=threading.Event)
    # Whether the user has already been told how it ended.
    reported: bool = False


class Actions:
    """Those that are not reflected yet in what the screen shows.

    `on_end` is called from the thread of the action, once it has ended.
    """

    def __init__(self, on_end: Callable[[Action], None]) -> None:
        self._on_end = on_end
        self._found: list[Action] = []

    @property
    def untold(self) -> list[Action]:
        """Those whose end the user has not been told, because they go on or it was too late."""
        return [action for action in self._found if not action.reported]

    @property
    def told(self) -> list[Action]:
        """Those that only wait for a later read to show their effect."""
        return [action for action in self._found if action.reported]

    def busy(self, engagement_id: str) -> str | None:
        """What is being done with that engagement, such as `stopping…`."""
        for action in self._found:
            if action.engagement_id == engagement_id:
                return action.name + "…"
        return None

    def begin(self, action: Action) -> None:
        self._found.append(action)
        # Not a Textual worker: on quitting, it cancels those whose thread has not started yet.
        context = copy_context()
        threading.Thread(target=context.run, args=(self._run, action)).start()

    def forget(self, action: Action) -> None:
        self._found.remove(action)

    def _run(self, action: Action) -> None:
        try:
            action.result = action.operation(action.engagement_id)
        except HdockError as error:
            action.error = error
        except Exception as error:
            action.error = unexpected(error)
        finally:
            action.ended.set()
        self._on_end(action)

    async def finish(self) -> None:
        """With the interface already closed, waits for them and says how they end.

        Raises `HdockError` if any of them fails.
        """
        errors = []
        for action in self.untold:
            if not action.ended.is_set():
                terminal.write("Finishing: {} {}…".format(action.name, action.engagement_id))
            while not action.ended.is_set():
                # Without blocking, so that Ctrl+C still works.
                await asyncio.sleep(0.05)
            if action.error is not None:
                errors.append(str(action.error))
            elif isinstance(action.result, Archive):
                terminal.write_archive(action.result)
            elif action.result.warning is not None:
                terminal.write("Warning: " + action.result.warning)
        if errors:
            raise HdockError("\n".join(errors))
