"""The files of an engagement, as a tree that takes the whole terminal."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import PurePath

from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal
from textual.message import Message
from textual.widgets import Static, Tree
from textual.widgets.tree import TreeNode

from hdock.core import files
from hdock.core.errors import HdockError, unexpected
from hdock.core.files import ROOT, Folder, Item, Kind
from hdock.core.safe_text import printable
from hdock.text import ago, file_size
from hdock.tui.dialogs import LateScreen
from hdock.tui.widgets import KeyHint, is_closing, rich_style


@dataclass(frozen=True)
class Place:
    """What a line of the tree is about. `folder` is itself, or the one it is in."""

    path: PurePath
    folder: PurePath


class FilesTree(Tree[Place]):
    BINDINGS = [Binding("j", "cursor_down", show=False), Binding("k", "cursor_up", show=False)]


class FilesScreen(LateScreen[HdockError]):
    """Returns the reason if the files cannot be shown.

    `open_folder` receives the folder to open in the file manager. The files themselves are never
    opened: the container may have written them.
    """

    BINDINGS = [
        Binding("escape", "dismiss(None)"),
        Binding("o", "open_folder"),
        Binding("r", "read_again"),
    ]

    @dataclass
    class Loaded(Message):
        """With `ROOT`, the whole tree changes. Without it, only the folders just unfolded."""

        folders: dict[PurePath, Folder]

    @dataclass
    class Failed(Message):
        error: HdockError

    def __init__(
        self, engagement_id: str, directory: str, open_folder: Callable[[PurePath], None]
    ) -> None:
        super().__init__()
        self._engagement_id = engagement_id
        self._open_folder = open_folder
        self._directory = Text(directory)
        self._tree = FilesTree(self._directory, Place(ROOT, ROOT))
        # Those that have been read, whether unfolded or not.
        self._folders: dict[PurePath, Folder] = {}
        self._places: dict[PurePath, TreeNode[Place]] = {}
        self._reading_again = False

    def compose(self) -> ComposeResult:
        with Container(id="tree", classes="panel") as panel:
            panel.border_title = "Files of " + self._engagement_id
            yield self._tree
        with Horizontal(id="keys"):
            yield KeyHint("Enter", "Fold or unfold", "fold")
            yield KeyHint("o", "Open the folder", "open_folder")
            yield KeyHint("r", "Read again", "read_again")
            yield Static(id="space")
            yield KeyHint("Esc", "Back", "dismiss(None)")

    def on_mount(self) -> None:
        self._read(None)

    def action_fold(self) -> None:
        self._tree.action_toggle_node()

    def action_open_folder(self) -> None:
        node = self._tree.cursor_node or self._tree.root
        self._open_folder(node.data.folder)

    def action_read_again(self) -> None:
        # Holding the key down would start one read after another.
        if self._folders and not self._reading_again:
            self._reading_again = True
            self._read(tuple(self._folders))

    @work(thread=True)
    def _read(self, folders: tuple[PurePath, ...] | None) -> None:
        """None is for the first time: all of them, if there are not too many."""
        try:
            if folders is None:
                found = files.read_tree(self._engagement_id)
            else:
                found = files.read(self._engagement_id, folders)
        except HdockError as error:
            self.post_message(self.Failed(error))
        except Exception as error:
            self.post_message(self.Failed(unexpected(error)))
        else:
            self.post_message(self.Loaded(found))

    @on(Failed)
    def _failed(self, event: Failed) -> None:
        if not self._is_gone():
            self.close_with(event.error)

    @on(Loaded)
    def _loaded(self, event: Loaded) -> None:
        if self._is_gone():
            return
        if not self._folders:
            self._folders = event.folders
            self._draw(set(event.folders))
        elif ROOT in event.folders:
            self._reading_again = False
            self._folders.update(event.folders)
            self._draw({path for path, node in self._places.items() if node.is_expanded})
        else:
            for path, folder in event.folders.items():
                # It may have been unfolded twice, or be gone if everything was read again.
                if path not in self._folders and self._is_folder(path):
                    self._folders[path] = folder
                    self._fill(path, set())

    @on(Tree.NodeExpanded)
    def _unfolded(self, event: Tree.NodeExpanded[Place]) -> None:
        path = event.node.data.path
        if path not in self._folders:
            self._read((path,))

    def _is_gone(self) -> bool:
        """Whether it was closed without waiting."""
        return is_closing(self) or self not in self.app.screen_stack

    def _is_folder(self, path: PurePath) -> bool:
        """Whether it is in the tree, and as a folder: the container can change it for a link."""
        return path in self._places and self._places[path].allow_expand

    def _draw(self, unfolded: set[PurePath]) -> None:
        """The whole tree again, with the same line selected if it is still there."""
        node = self._tree.cursor_node
        line = max(0, self._tree.cursor_line)
        with self.app.batch_update():
            self._tree.reset(self._directory, Place(ROOT, ROOT))
            self._places = {ROOT: self._tree.root}
            self._fill(ROOT, unfolded)
            if ROOT in unfolded:
                self._tree.root.expand()
        # The rest are gone. If one comes back, it has to be read.
        self._folders = {
            path: folder for path, folder in self._folders.items() if self._is_folder(path)
        }
        # Asking for the last line numbers them all: until then, the new nodes have none.
        last = self._tree.last_line
        if node is not None and node.data.path in self._places:
            line = max(0, self._places[node.data.path].line)
        self._tree.cursor_line = min(line, last)
        self._tree.scroll_to_line(self._tree.cursor_line, animate=False)

    def _fill(self, path: PurePath, unfolded: set[PurePath]) -> None:
        """Puts below a folder what it has and, in turn, in those that have been read."""
        node = self._places[path]
        folder = self._folders[path]
        node.remove_children()
        for item in folder.items:
            inside = path / item.name
            if item.kind == Kind.FOLDER:
                self._places[inside] = node.add(
                    self._label(item), Place(inside, inside), expand=inside in unfolded
                )
                if inside in self._folders:
                    self._fill(inside, unfolded)
            else:
                self._places[inside] = node.add_leaf(self._label(item), Place(inside, path))
        if folder.left_out:
            text = Text("… and {} more".format(folder.left_out), rich_style(self, "$muted"))
            node.add_leaf(text, Place(path, path))
        self._add_note(node, folder)

    def _label(self, item: Item) -> Text:
        """Never as markup: the container chooses the names."""
        label = Text(printable(item.name))
        if item.kind == Kind.FILE:
            self._append(label, "{}, {}".format(file_size(item.size), ago(item.idle)))
        elif item.kind == Kind.LINK:
            label.append(" → " + printable(item.target), rich_style(self, "$muted"))
        elif item.kind == Kind.SPECIAL:
            self._append(label, "not a regular file")
        elif item.kind == Kind.UNREADABLE:
            self._append(label, "cannot be read", "$warning")
        return label

    def _add_note(self, node: TreeNode[Place], folder: Folder) -> None:
        """What can only be said of a folder once it has been read."""
        label = node.label.copy()
        if folder.problem is not None:
            self._append(label, "cannot be read: " + printable(folder.problem), "$warning")
        elif not folder.items:
            self._append(label, "empty")
        else:
            return
        node.set_label(label)

    def _append(self, label: Text, note: str, style: str = "$muted") -> None:
        label.append("  " + note, rich_style(self, style))
