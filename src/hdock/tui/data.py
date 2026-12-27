"""What the main screen reads from `core` each time."""

from dataclasses import dataclass

from hdock.core import images, inventory, paths
from hdock.core.images import Image
from hdock.core.inventory import ForeignDir
from hdock.tui.detail import Row
from hdock.tui.widgets import short_path


@dataclass(frozen=True)
class Data:
    """`foreign` is empty unless it is asked for."""

    rows: list[Row]
    images: list[Image]
    workspaces_dir: str
    foreign: list[ForeignDir]


def read_data(with_foreign: bool) -> Data:
    """It blocks, so it goes in a thread."""
    rows = [
        Row(status, short_path(paths.workspace_dir(status.id))) for status in inventory.list_all()
    ]
    foreign = []
    if with_foreign:
        foreign = inventory.foreign_dirs()
    workspaces_dir = short_path(paths.load_settings().workspaces_dir)
    return Data(rows, images.list_all(), workspaces_dir, foreign)
