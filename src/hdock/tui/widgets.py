"""What several panels share: the key hints, and how the data is written."""

from datetime import datetime
from pathlib import Path

from textual.dom import DOMNode
from textual.widgets import Static

from hdock.core.images import Image
from hdock.core.inventory import EngagementStatus, State
from hdock.text import DATE_FORMAT, ago

UNKNOWN = "unknown"

# Color and weight of each state. Always next to its name: the color is never the only clue.
STATE_STYLES = {
    State.RUNNING: "bold $success",
    State.STOPPED: "$muted",
    State.NO_CONTAINER: "$warning",
    State.NO_WORKSPACE: "$error",
}
# While an action is under way, its name replaces the state.
BUSY_STYLE = "$accent"


class KeyHint(Static):
    """A key and what it does. It can also be clicked.

    It is not a `[@click]` link because Textual gives those a color and an underline of its own.
    """

    def __init__(self, key: str = "", label: str = "", action: str = "", width: int = 0) -> None:
        super().__init__()
        self._width = width
        self.change(key, label, action)

    def change(self, key: str, label: str, action: str) -> None:
        self._action = action
        self.update("[bold $accent]{}[/] {}".format(key.ljust(self._width), label))

    async def on_click(self) -> None:
        await self.screen.run_action(self._action)


def is_closing(node: DOMNode) -> bool:
    """Whether Textual is already removing the widgets: it still delivers messages meanwhile."""
    return not node.app.is_running


def rich_style(node: DOMNode, style: str) -> str:
    """Tables and trees take Rich text, which does not know the theme's variables."""
    variables = node.app.theme_variables
    return " ".join(variables.get(word.removeprefix("$"), word) for word in style.split())


def created_text(status: EngagementStatus) -> str:
    if status.created_at is None:
        return UNKNOWN
    return status.created_at.strftime(DATE_FORMAT)


def built_text(image: Image, now: datetime) -> str:
    built_at = image.built_at.astimezone(now.tzinfo)
    if built_at.date() == now.date():
        return "today " + built_at.strftime("%H:%M")
    return ago(now - built_at)


def short_path(path: Path) -> str:
    home = str(Path.home()) + "/"
    text = str(path)
    if text.startswith(home):
        return "~/" + text.removeprefix(home)
    return text
