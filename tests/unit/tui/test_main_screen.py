"""What the main screen shows, in each size and in each state."""

import re
from pathlib import Path

import pytest
from driver import NARROW, WIDE, use
from fake_core import built, engagement, missing

import hdock.tui
from hdock.core.inventory import State
from hdock.core.metadata import Kind
from hdock.tui.main_screen import MainScreen


@pytest.mark.parametrize(
    ("size", "visible", "hidden"),
    [
        ((120, 34), ["─ Engagements", "─ Images", "Next panel", "11, 1.2 MB"], ["i Images"]),
        ((153, 34), ["─ Engagements", "─ Images", "Next panel", "11, 1.2 MB"], ["i Images"]),
        ((120, 29), ["─ Engagements", "11, 1.2 MB"], ["─ Images"]),
        ((80, 24), ["─ Engagements", "i Images"], ["─ Images", "Next panel", "Files"]),
    ],
)
def test_main_screen_fits_the_terminal(core, size, visible, hidden):
    """Each size shows its panels, and everything in them is whole.

    Case: at 80x24 a panel pushes the key bar off the screen, or a column is cut.
    Affects: tui.main_screen, tui.tables, tui.detail, hdock.tcss
    How: two engagements and an image, in the sizes where the layout changes.
    """

    async def scenario(terminal):
        text = terminal.text
        for expected in [
            "running",
            "2026-12-23 18:44",
            "Web practice",
            "hdock:light-2026.12.23",
            "~/.local/share/hdock/workspaces/lab-demo",
            *visible,
        ]:
            assert expected in text
        for unexpected in hidden:
            assert unexpected not in text
        assert text.splitlines()[-1].rstrip().endswith("q Quit")

    use(scenario, size)


def test_missing_data_is_named(core):
    """What is not known has a text, and core's warning explains why.

    Case: an engagement without a workspace breaks the screen or shows None.
    Affects: tui.detail, tui.tables
    How: only a container is left; its workspace must not be measured.
    """
    core.statuses = [engagement("old-lab", State.NO_WORKSPACE, warning="Its files are gone.")]

    async def scenario(terminal):
        row = terminal.text.splitlines()[2]
        assert re.search(r"old-lab +- +no workspace +- +unknown", row)
        assert re.search(r"Files +unknown", terminal.text)
        assert "Its files are gone." in terminal.text
        assert core.measured == []

    use(scenario)


@pytest.mark.parametrize(
    ("built_at", "expected"),
    [
        ("2026-12-24T00:05:00+01:00", "today 00:05"),
        ("2026-12-23T23:55:00+01:00", "16 hours ago"),
        ("2026-12-14T10:00:00+01:00", "10 days ago"),
        # The same instant as 00:30 of today, in the time zone of the machine.
        ("2026-12-23T23:30:00+00:00", "today 00:30"),
    ],
)
def test_build_date_of_an_image_is_relative(core, built_at, expected):
    """The time is shown only for the images built today.

    Case: yesterday's image says "today", and an engagement starts with old packages.
    Affects: tui.widgets.built_text, tui.tables.ImagesPanel
    How: images around midnight, one of them in another time zone, at a fixed time.
    """
    core.images = [built("light", built_at)]

    async def scenario(terminal):
        assert expected in terminal.text

    use(scenario)


def test_empty_lists_say_so(core):
    """With nothing to show, each panel says it.

    Case: on first use the screen is blank and seems to be still loading.
    Affects: tui.tables.ListPanel
    How: without engagements or images, and then with one engagement.
    """
    core.statuses, statuses = [], core.statuses
    core.images = []

    async def scenario(terminal):
        assert "There are no engagements." in terminal.text
        assert "There are no images." in terminal.text
        core.statuses = statuses
        await terminal.refresh()
        assert "There are no engagements." not in terminal.text
        assert terminal.selected == "lab-demo"

    use(scenario)


def test_data_is_not_markup(core):
    """A description with markup is shown as it was written.

    Case: a program in the container edits engagement.yaml and changes or breaks the screen.
    Affects: tui.detail.Detail
    How: a description with a valid tag and a warning with one that is not closed.
    """
    core.statuses = [engagement("lab-web", description="[bold]x[/]", warning="[red] damaged [/b]")]

    async def scenario(terminal):
        assert "[bold]x[/]" in terminal.text
        assert "[red] damaged [/b]" in terminal.text

    use(scenario)


def test_images_replace_the_engagements_when_narrow(core):
    """In a narrow terminal, `i` swaps the lists, and the focus follows.

    Case: the keys move the selection of a list that is not shown.
    Affects: tui.main_screen, hdock.tcss
    How: `i` twice at 80x24; at 120x34, where both fit, it does nothing.
    """

    async def narrow(terminal):
        await terminal.press("i")
        assert "─ Images" in terminal.text
        assert "─ Engagements" not in terminal.text
        assert terminal.app.focused.id == "images"
        await terminal.press("i")
        assert "─ Engagements" in terminal.text
        assert terminal.app.focused.id == "engagements"

    async def wide(terminal):
        await terminal.press("i")
        assert not terminal.main.has_class("-images")
        assert terminal.app.focused.id == "engagements"

    use(narrow, NARROW)
    use(wide)


@pytest.mark.parametrize(
    ("state", "hints", "calls", "files"),
    [
        (
            State.RUNNING,
            [
                "Enter  Open a shell",
                "x      Stop and close shells",
                "e      Edit its details",
                "p      See its scope",
                "t      See its files",
                "o      Open its folder",
                "d      Delete",
            ],
            ["shell", "stop"],
            True,
        ),
        (
            State.STOPPED,
            [
                "Enter  Start and open",
                "s      Start only",
                "e      Edit its details",
                "p      See its scope",
                "t      See its files",
                "o      Open its folder",
                "a      Archive",
                "d      Delete",
            ],
            ["shell", "start", "archive"],
            True,
        ),
        (
            State.NO_CONTAINER,
            [
                "Enter  Start and open",
                "s      Start only",
                "e      Edit its details",
                "p      See its scope",
                "t      See its files",
                "o      Open its folder",
                "a      Archive",
                "d      Delete",
            ],
            ["shell", "start", "archive"],
            True,
        ),
        (State.NO_WORKSPACE, ["d      Delete the container"], [], False),
    ],
)
@pytest.mark.parametrize("size", [WIDE, (120, 29), NARROW])
def test_each_state_has_its_actions(core, state, hints, calls, files, size):
    """In each state only its actions are shown, and the other keys do nothing.

    Case: `s` on an engagement that is already running does something, an engagement without a
        container cannot be used again, or its last action does not fit.
    Affects: tui.detail.ACTIONS, tui.main_screen
    How: every key in each state, with the detail that has most to show: an audit that is not
        ready. It goes back to its state before the next key. Some open another screen or a
        dialog, which Esc closes.
    """
    opened = []
    screens = ["DetailsScreen", "ScopeScreen", "FilesScreen", "DeleteScreen"]
    if "archive" in calls:
        screens.insert(3, "ArchivedScreen")
    if not files:
        screens = ["ConfirmScreen"]

    async def scenario(terminal):
        shown = [hint for hint in terminal.main.query("#actions KeyHint") if hint.display]
        assert len(shown) == len(hints)
        assert ("Not ready: 1 thing missing" in terminal.text) == files
        for hint in hints:
            assert hint in terminal.text
        for key in ("enter", "s", "x", "e", "p", "t", "o", "a", "d"):
            core.statuses = [engagement("lab-web", state, kind=Kind.AUDIT, client="ACME")]
            await terminal.refresh()
            await terminal.press(key)
            if terminal.app.screen is not terminal.main:
                opened.append(type(terminal.app.screen).__name__)
                await terminal.press("escape")
        assert sorted(call[0] for call in core.calls) == sorted(calls)
        assert opened == screens
        assert len(core.listed) == int(files)
        await terminal.until(lambda: len(core.opened) == int(files))

    core.statuses = [engagement("lab-web", state, kind=Kind.AUDIT, client="ACME")]
    core.problems = missing(("scope.yaml", "targets"))
    use(scenario, size)


@pytest.mark.parametrize("size", [WIDE, (110, 24)])
def test_missing_container_can_be_created_again(core, size):
    """The details say that starting it creates a container, and that the files are kept.

    Case: the user believes that the engagement is lost and deletes its data.
    Affects: tui.detail.Detail
    How: an engagement without a container, also in the smallest size that shows warnings.
    """

    async def scenario(terminal):
        shown = " ".join(terminal.text.replace("│", " ").split())
        assert "its files are kept" in shown
        assert "with the same image" in shown

    core.statuses = [engagement("lab-web", State.NO_CONTAINER)]
    use(scenario, size)


def test_only_enter_opens_the_shell(core):
    """A click on the selected row does not open the shell; Enter does.

    Case: a click to focus the table starts a container that was stopped on purpose.
    Affects: tui.tables.EngagementsTable
    How: two clicks on the selected row and then Enter.
    """

    async def scenario(terminal):
        for _ in range(2):
            await terminal.pilot.click("#engagements", offset=(3, 1))
        await terminal.settle()
        assert terminal.selected == "lab-demo"
        assert core.calls == []
        await terminal.press("enter")
        assert [call[:2] for call in core.calls] == [("shell", "lab-demo")]

    use(scenario)


def test_hints_can_be_clicked(core):
    """Clicking an action of the detail does the same as its key.

    Case: the action is looked up in the wrong place and the click does nothing.
    Affects: tui.widgets.KeyHint
    How: a click on the second action of a running engagement, which is stopping it.
    """

    async def scenario(terminal):
        hints = list(terminal.main.query("#actions KeyHint"))
        await terminal.pilot.click(hints[1])
        await terminal.settle()
        assert core.calls == [("stop", "lab-demo")]

    use(scenario)


def test_styles_do_not_write_colors():
    """The colors come only from the theme.

    Case: a color written in the styles does not change with the theme.
    Affects: hdock.tcss
    How: hexadecimal and rgb() values are searched for.
    """
    source = (Path(hdock.tui.__file__).parent / "hdock.tcss").read_text(encoding="utf-8")
    assert re.findall(r":[^;{}]*(?:#[0-9a-fA-F]{3,8}\b|rgba?\()[^;{}]*;", source) == []


def test_manual_has_the_keys_of_the_tui():
    """Every key of the main screen is in the manual, and the manual has no others.

    Case: a key changes and the manual keeps the old one.
    Affects: docs/usage.md, tui.main_screen
    How: the bindings against the first column of the table of keys.
    """
    names = {"slash": "/", "escape": "Esc"}
    keys = {names.get(binding.key, binding.key) for binding in MainScreen.BINDINGS}
    # These belong to Textual and to the tables.
    keys |= {"Enter", "Tab", "j", "k", "Shift+P", "Ctrl+Q"}
    manual = Path(__file__).parents[3] / "docs" / "usage.md"
    section = manual.read_text(encoding="utf-8").partition("## 9. The terminal interface")[2]
    # The keys of the tree of files are in a section of its own.
    section = section.partition("\n##")[0]
    rows = [line.split("|")[1] for line in section.splitlines() if line.startswith("| `")]
    assert {key for row in rows for key in re.findall("`(.+?)`", row)} == keys
