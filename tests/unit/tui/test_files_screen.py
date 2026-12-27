"""The files of an engagement as a tree."""

import threading
from datetime import timedelta
from pathlib import PurePath

import pytest
from driver import NARROW, WIDE, use

from hdock.core.errors import HdockError
from hdock.core.files import ROOT, Folder, Item, Kind

EVIDENCE = PurePath("evidence")
SHOTS = PurePath("evidence/shots")


def folder(*items, **options):
    return Folder(tuple(items), **options)


def directory(name):
    return Item(name, Kind.FOLDER)


def file(name, size=10):
    return Item(name, Kind.FILE, size, timedelta(hours=3))


@pytest.fixture
def small(core):
    """Everything has been read: `evidence/shots/login.png`, `evidence/nmap.xml`, `scope.yaml`."""
    core.folders = {
        ROOT: folder(directory("evidence"), file("scope.yaml", 884)),
        EVIDENCE: folder(file("nmap.xml", 12_345), directory("shots")),
        SHOTS: folder(file("login.png")),
    }
    return core


@pytest.fixture
def large(core):
    """Only the first level has been read."""
    core.folders = {ROOT: folder(directory("evidence"), file("scope.yaml"))}
    core.unread = {
        EVIDENCE: folder(file("nmap.xml"), directory("shots")),
        SHOTS: folder(file("login.png")),
    }
    return core


def lines(terminal):
    """The lines of the tree, without the frame or the spaces on the right."""
    inside = [line[2:-2].rstrip() for line in terminal.text.splitlines()[1:-2]]
    return [line for line in inside if line]


@pytest.mark.parametrize("size", [WIDE, (120, 29), NARROW])
def test_files_of_the_selected_engagement_are_shown(small, size):
    """`t` shows the whole tree, with sizes and dates, and Esc goes back.

    Case: the tree is of another engagement, it is cut, or it cannot be left.
    Affects: tui.files_screen, tui.main_screen, hdock.tcss
    How: a workspace with two levels, at the sizes of the design.
    """

    async def scenario(terminal):
        await terminal.press("j", "t")
        assert "Files of lab-web" in terminal.text
        assert lines(terminal) == [
            "▼ ~/.local/share/hdock/workspaces/lab-web",
            "├── ▼ evidence",
            "│   ├── nmap.xml  12.3 KB, 3 hours ago",
            "│   └── ▼ shots",
            "│       └── login.png  10 B, 3 hours ago",
            "└── scope.yaml  884 B, 3 hours ago",
        ]
        last = terminal.text.splitlines()[-1]
        for hint in ("Enter Fold or unfold", "o Open the folder", "r Read again", "Esc Back"):
            assert hint in last
        await terminal.press("escape")
        assert terminal.app.screen is terminal.main
        assert terminal.selected == "lab-web"

    use(scenario, size)
    assert small.listed == [("lab-web", None)]


def test_names_are_shown_as_they_are(core):
    """Names are neither formatted nor obeyed, and what is special says so.

    Case: a file named `[red]` disappears, or one with an escape code changes the terminal.
    Affects: tui.files_screen.FilesScreen
    How: names with markup, an escape code, a line break and text that changes direction, a link
        with an escape code in its target, and folders that are empty, incomplete or unreadable.
    """
    core.folders = {
        ROOT: folder(
            file("[red]a[bold]"),
            file("b\x1b[2J\nc\u202e"),
            Item("link", Kind.LINK, target="/etc/\x1b[2J"),
            Item("odd", Kind.UNREADABLE),
            Item("pipe", Kind.SPECIAL),
            directory("x-empty"),
            directory("y-many"),
            directory("z-closed"),
        ),
        PurePath("x-empty"): Folder(),
        PurePath("y-many"): folder(file("0"), left_out=19_000),
        PurePath("z-closed"): Folder(problem="Permission denied"),
    }

    async def scenario(terminal):
        await terminal.press("t")
        assert lines(terminal)[1:] == [
            "├── [red]a[bold]  10 B, 3 hours ago",
            "├── b\\x1b[2J\\nc\\u202e  10 B, 3 hours ago",
            "├── link → /etc/\\x1b[2J",
            "├── odd  cannot be read",
            "├── pipe  not a regular file",
            "├── ▼ x-empty  empty",
            "├── ▼ y-many",
            "│   ├── 0  10 B, 3 hours ago",
            "│   └── … and 19000 more",
            "└── ▼ z-closed  cannot be read: Permission denied",
        ]

    use(scenario)


@pytest.mark.parametrize("key", ["enter", "space", "click"])
def test_folders_are_read_when_they_are_unfolded(large, key):
    """In a large workspace, each folder is read the first time it is unfolded.

    Case: the folder seems empty, or folding and unfolding it reads the disk each time.
    Affects: tui.files_screen.FilesScreen
    How: a folder is unfolded, folded and unfolded, with each key and with the mouse.
    """

    async def toggle(terminal):
        if key == "click":
            await terminal.pilot.click("FilesTree", offset=(8, 1))
            await terminal.settle()
        else:
            await terminal.press(key)

    async def scenario(terminal):
        await terminal.press("t")
        folded = [
            "▼ ~/.local/share/hdock/workspaces/lab-demo",
            "├── ▶ evidence",
            "└── scope.yaml  10 B, 3 hours ago",
        ]
        assert lines(terminal) == folded
        await terminal.press("j")
        await toggle(terminal)
        unfolded = lines(terminal)
        assert unfolded[1:4] == [
            "├── ▼ evidence",
            "│   ├── nmap.xml  10 B, 3 hours ago",
            "│   └── ▶ shots",
        ]
        await toggle(terminal)
        assert lines(terminal) == folded
        await toggle(terminal)
        assert lines(terminal) == unfolded

    use(scenario)
    assert large.listed == [("lab-demo", None), ("lab-demo", ["evidence"])]


@pytest.mark.parametrize(
    ("moves", "opened"),
    [
        ([], "/w/lab-demo"),
        (["j"], "/w/lab-demo/evidence"),
        (["down", "j"], "/w/lab-demo/evidence"),
        (["j", "j", "j"], "/w/lab-demo/evidence/shots"),
        (["j", "j", "j", "k", "j", "j"], "/w/lab-demo/evidence/shots"),
        (["j", "j", "j", "j", "j"], "/w/lab-demo"),
    ],
)
def test_folder_of_the_selected_line_is_opened(small, moves, opened):
    """`o` opens the selected folder, or the one that contains the selected file.

    Case: it opens the file itself, which the container may have written, or always the workspace.
    Affects: tui.files_screen, tui.flows.Flows.open_folder
    How: the workspace, two folders and one file of each one; moving with letters and arrows.
    """

    async def scenario(terminal):
        await terminal.press("t", *moves, "o")
        await terminal.until(lambda: small.opened == [opened])
        assert "lab-demo: opening " in terminal.text
        assert "Files of lab-demo" in terminal.text

    use(scenario)


def test_folder_that_does_not_open_leaves_the_tree(small):
    """The reason is shown over the tree, which is still there afterwards.

    Case: the error closes the tree, or stays hidden behind it.
    Affects: tui.files_screen, tui.main_screen
    How: a file manager that fails.
    """

    def fail():
        raise HdockError("Cannot run nautilus")

    small.file_manager = fail

    async def scenario(terminal):
        await terminal.press("t", "o")
        await terminal.shows("Cannot run nautilus")
        await terminal.press("escape")
        assert "Files of lab-demo" in terminal.text

    use(scenario)


def test_reading_again_keeps_the_place(small):
    """`r` shows what has changed, with the same folders unfolded and the same line selected.

    Case: looking for a new file means unfolding everything again, or what was deleted stays.
    Affects: tui.files_screen.FilesScreen
    How: `shots` is folded and selected; then there is a new file before it, one less after it,
        and a new folder, which is folded.
    """

    async def scenario(terminal):
        await terminal.press("t", "j", "j", "j", "enter")
        small.folders[ROOT] = folder(directory("evidence"), directory("loot"))
        small.folders[EVIDENCE] = folder(file("a.txt"), file("nmap.xml", 20), directory("shots"))
        await terminal.press("r")
        assert lines(terminal) == [
            "▼ ~/.local/share/hdock/workspaces/lab-demo",
            "├── ▼ evidence",
            "│   ├── a.txt  10 B, 3 hours ago",
            "│   ├── nmap.xml  20 B, 3 hours ago",
            "│   └── ▶ shots",
            "└── ▶ loot",
        ]
        await terminal.press("o")
        await terminal.until(lambda: small.opened == ["/w/lab-demo/evidence/shots"])

    use(scenario)


def test_reading_again_does_not_lose_sight_of_the_line(core):
    """The selected line is still on the screen, even if there are many new ones before it.

    Case: a tool leaves 50 files, and after `r` the selection has to be looked for.
    Affects: tui.files_screen.FilesScreen
    How: the last of 100 files is selected, and then there are 50 more at the beginning.
    """
    items = [file("{:03}".format(number)) for number in range(150)]
    core.folders = {ROOT: folder(*items[50:])}

    async def scenario(terminal):
        await terminal.press("t", "end")
        assert "└── 149" in terminal.text
        core.folders = {ROOT: folder(*items)}
        await terminal.press("r")
        assert "└── 149" in terminal.text

    use(scenario)


def test_folder_changed_for_a_link_loses_its_files(small):
    """When reading again, a folder that is now a link cannot be unfolded.

    Case: the tree still shows the old files below the link, as if they were in it.
    Affects: tui.files_screen.FilesScreen
    How: `evidence` changes for a link, and later it is a folder again, which has to be read.
    """
    before = small.folders[ROOT]

    async def scenario(terminal):
        await terminal.press("t")
        small.folders[ROOT] = folder(Item("evidence", Kind.LINK, target="/etc"))
        await terminal.press("r")
        assert lines(terminal) == [
            "▼ ~/.local/share/hdock/workspaces/lab-demo",
            "└── evidence → /etc",
        ]
        small.folders[ROOT] = before
        await terminal.press("r")
        assert lines(terminal)[1:] == ["├── ▶ evidence", "└── scope.yaml  884 B, 3 hours ago"]

    use(scenario)


def test_notes_are_not_repeated(core):
    """What is said of a folder appears once, no matter how many times it is read.

    Case: after `r`, the folder says "empty  empty".
    Affects: tui.files_screen.FilesScreen
    How: a workspace that cannot be read, twice; a folder unfolded twice before its answer.
    """
    closed = Folder(problem="Permission denied")
    answer = threading.Event()

    async def unreadable(terminal):
        await terminal.press("t", "r")
        assert lines(terminal) == [
            "▼ ~/.local/share/hdock/workspaces/lab-demo  cannot be read: Permission denied"
        ]

    async def impatient(terminal):
        await terminal.press("t", "j")
        core.disk = lambda: answer.wait(20)
        await terminal.pilot.press("enter", "enter", "enter")
        await terminal.until(lambda: len(core.listed) == 5)
        answer.set()
        await terminal.settle()
        assert lines(terminal)[1:] == ["└── ▼ evidence  empty"]

    core.folders = {ROOT: closed}
    use(unreadable)
    core.folders = {ROOT: folder(directory("evidence"))}
    core.unread = {EVIDENCE: Folder()}
    try:
        use(impatient)
    finally:
        answer.set()


def test_late_answer_does_not_unfold(large):
    """A folder that was folded again before it was read stays folded.

    Case: in a slow disk, the folders unfold by themselves while moving around.
    Affects: tui.files_screen.FilesScreen
    How: Enter twice before the first answer.
    """
    answer = threading.Event()

    async def scenario(terminal):
        await terminal.press("t", "j")
        large.disk = lambda: answer.wait(20)
        await terminal.pilot.press("enter", "enter")
        await terminal.until(lambda: len(large.listed) == 2)
        answer.set()
        await terminal.settle()
        assert lines(terminal)[1] == "├── ▶ evidence"

    try:
        use(scenario)
    finally:
        answer.set()


def test_holding_read_again_reads_once(small):
    """`r` does nothing while everything is being read again.

    Case: holding the key down starts thirty reads of a slow disk.
    Affects: tui.files_screen.FilesScreen
    How: three times before the first answer, and once after it.
    """
    answer = threading.Event()

    async def scenario(terminal):
        await terminal.press("t")
        small.disk = lambda: answer.wait(20)
        await terminal.pilot.press("r", "r", "r")
        answer.set()
        await terminal.settle()
        assert len(small.listed) == 2
        await terminal.press("r")
        assert len(small.listed) == 3

    try:
        use(scenario)
    finally:
        answer.set()


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (HdockError("/w/lab-demo is missing"), "/w/lab-demo is missing"),
        (RuntimeError("odd"), "Unexpected error"),
    ],
)
@pytest.mark.parametrize("keys", [["t"], ["t", "r"]])
def test_engagement_that_cannot_be_read_says_why(small, keys, error, reason):
    """If there is nothing to show, a dialog says why, on the main screen.

    Case: the tree stays empty, or an error in a thread closes hdock.
    Affects: tui.files_screen, tui.flows.Flows.show_files
    How: it fails when opening the tree and when reading it again, with and without a message.
    """

    def fail():
        if len(small.listed) == len(keys):
            raise error

    small.disk = fail

    async def scenario(terminal):
        for key in keys:
            await terminal.press(key)
        assert reason in terminal.text
        await terminal.press("escape")
        assert terminal.app.screen is terminal.main

    use(scenario)


@pytest.mark.parametrize("error", [None, HdockError("too late")])
def test_tree_closed_before_it_is_read(small, error):
    """Esc goes back at once, and the answer that comes later is ignored.

    Case: with a slow disk the tree cannot be left, or it closes something else when it answers.
    Affects: tui.files_screen.FilesScreen
    How: it is closed without an answer, which arrives with another dialog open.
    """
    answer = threading.Event()

    def wait():
        answer.wait(20)
        if error is not None:
            raise error

    small.disk = wait

    async def scenario(terminal):
        await terminal.pilot.press("t")
        await terminal.shows("Files of lab-demo")
        await terminal.pilot.press("escape", "d")
        await terminal.shows("Type lab-demo to delete it")
        answer.set()
        await terminal.settle()
        assert "Type lab-demo to delete it" in terminal.text

    try:
        use(scenario)
    finally:
        answer.set()
