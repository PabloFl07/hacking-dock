"""What the main screen reads from `core` each time."""

from dataclasses import dataclass

from hdock.core import images, inventory, paths, readiness, workspaces
from hdock.core.images import Image
from hdock.core.inventory import ForeignDir
from hdock.core.workspaces import Leftover
from hdock.tui.detail import Row
from hdock.tui.widgets import short_path


@dataclass(frozen=True)
class Data:
    """`foreign` and `leftovers` are empty unless they are asked for."""

    rows: list[Row]
    images: list[Image]
    workspaces_dir: str
    foreign: list[ForeignDir]
    leftovers: list[Leftover]


def read_data(with_strangers: bool) -> Data:
    """It blocks, so it goes in a thread."""
    rows = []
    for status in inventory.list_all():
        directory = paths.workspace_dir(status.id)
        rows.append(Row(status, short_path(directory), readiness.stamp(directory)))
    foreign = []
    leftovers = []
    if with_strangers:
        foreign = inventory.foreign_dirs()
        leftovers = workspaces.leftovers()
    workspaces_dir = short_path(paths.load_settings().workspaces_dir)
    return Data(rows, images.list_all(), workspaces_dir, foreign, leftovers)
