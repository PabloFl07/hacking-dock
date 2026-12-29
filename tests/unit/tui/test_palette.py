"""The command palette."""

import pytest
from driver import use
from fake_core import engagement
from textual.command import CommandList

from hdock.core.inventory import State
from hdock.tui.new_dialogs import BuildScreen, NewScreen

GENERAL = ["New engagement", "Build an image", "Filter the engagements", "Quit"]


def offered(terminal):
    return [option.prompt.plain for option in terminal.app.screen.query_one(CommandList).options]


async def open_palette(terminal, typed=""):
    await terminal.press("P")
    await terminal.until(lambda: offered(terminal))
    if typed:
        await terminal.type(typed)


@pytest.mark.parametrize(
    ("status", "own"),
    [
        (
            engagement("lab", State.RUNNING),
            [
                "Open a shell",
                "Stop, closing its shells",
                "Edit its details",
                "See its scope",
                "See its files",
                "Open its folder",
                "Delete",
                "Delete only the container",
            ],
        ),
        (
            engagement("lab"),
            [
                "Start and open a shell",
                "Start only",
                "Edit its details",
                "See its scope",
                "See its files",
                "Open its folder",
                "Archive to a zip",
                "Delete",
                "Delete only the container",
            ],
        ),
        (
            engagement("lab", State.NO_CONTAINER),
            [
                "Start and open a shell",
                "Start only",
                "Edit its details",
                "See its scope",
                "See its files",
                "Open its folder",
                "Archive to a zip",
                "Delete",
            ],
        ),
        (engagement("lab", State.NO_WORKSPACE), ["Delete the container"]),
    ],
)
def test_palette_offers_what_can_be_done(core, status, own):
    """The palette has the actions of the selected engagement and the general ones, no others.

    Case: it offers to start what is running, or Textual's own commands.
    Affects: tui.main_screen.MainScreen.commands, tui.detail.commands_for, tui.app
    How: one engagement in each state.
    """
    core.statuses = [status]

    async def scenario(terminal):
        await open_palette(terminal)
        assert offered(terminal) == ["lab: " + text for text in own] + GENERAL

    use(scenario)


def test_palette_follows_the_build_and_the_filter(core, builder):
    """During a build it can be cancelled from the palette, but not started again.

    Case: a second build starts, or `Remove the filter` appears without one.
    Affects: tui.build.BuildPanel.commands, tui.tables
    How: a build under way and a filter without matches; then it is cancelled.
    """

    async def scenario(terminal):
        await terminal.press("b", "enter", "slash", *"zzz", "enter")
        await open_palette(terminal)
        assert offered(terminal) == [
            "New engagement",
            "Hide the output of the build",
            "Cancel the build",
            "Filter the engagements",
            "Remove the filter",
            "Quit",
        ]
        await terminal.type("cancel")
        await terminal.until(lambda: offered(terminal) == ["Cancel the build"])
        await terminal.press("enter")
        await terminal.shows("What it has done so far is lost.")

    use(scenario)


@pytest.mark.parametrize("accepted", [True, False])
def test_only_the_container_is_deleted(core, accepted):
    """The palette deletes the container after asking, and never the data.

    Case: the data is deleted with the container, or without asking.
    Affects: tui.flows.Flows.delete_container, tui.detail.commands_for
    How: the command, and then its button or Esc.
    """

    async def scenario(terminal):
        await open_palette(terminal, "only cont")
        await terminal.until(lambda: len(offered(terminal)) == 1)
        await terminal.press("enter")
        await terminal.shows("No directory is touched.")
        assert core.calls == []
        if accepted:
            terminal.app.screen.query_one("#yes").press()
            await terminal.settle()
            assert core.calls == [("remove_container", "lab-demo")]
            assert "no container" in terminal.text
        else:
            await terminal.press("escape")
            assert core.calls == []

    use(scenario)


def test_command_is_not_used_on_another_engagement(core):
    """If the selected engagement goes away with the palette open, its command does nothing.

    Case: a read that ends late changes the selection, and another container is stopped.
    Affects: tui.main_screen.MainScreen.run_command
    How: the command is taken, and the selection changes before running it.
    """

    async def scenario(terminal):
        [stop] = [command for command in terminal.main.commands() if command.action == "stop"]
        core.statuses = [engagement("lab-web", State.RUNNING)]
        await terminal.refresh()
        await terminal.main.run_command(stop)
        await terminal.settle()

    use(scenario)
    assert core.calls == []


def test_palette_does_not_open_over_a_dialog(core):
    """With a dialog open, `P` is only a letter.

    Case: a command of the main screen opens a second dialog on top of the first.
    Affects: tui.app.HdockApp.action_command_palette
    How: `P` in the creation dialog, which has a text field, and in the build one.
    """

    async def scenario(terminal):
        await terminal.press("n", "P")
        assert isinstance(terminal.app.screen, NewScreen)
        assert terminal.app.screen.query_one("#id").value == "P"
        await terminal.press("escape", "b", "P")
        assert isinstance(terminal.app.screen, BuildScreen)

    use(scenario)
