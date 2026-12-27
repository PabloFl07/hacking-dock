"""Building an image from the TUI."""

import re
from pathlib import Path

import pytest
from driver import NARROW, WIDE, use

import hdock.tui
from hdock.constants import STEP_MARKER
from hdock.core import tools
from hdock.core.errors import PodmanError
from hdock.tui.build import STEPS
from hdock.tui.new_dialogs import BuildScreen


def test_modes_are_chosen_before_building(core, builder, monkeypatch):
    """With several modes none is marked, and it can only be built with at least one.

    Case: it builds a mode that nobody asked for, or an empty list reaches `core`.
    Affects: tui.new_dialogs.BuildScreen
    How: three modes, of which two are marked with the arrows and the space bar.
    """
    monkeypatch.setattr(tools, "available_modes", lambda: ["ad", "light", "web"])

    async def scenario(terminal):
        await terminal.press("b")
        dialog = terminal.app.screen
        assert dialog.query_one("#start").disabled
        await terminal.press("space")
        assert not dialog.query_one("#start").disabled
        await terminal.press("space")
        assert dialog.query_one("#start").disabled
        await terminal.press("space", "down", "down", "space", "down", "enter")
        assert builder.modes == [["ad", "web"]]

    use(scenario)


def test_steps_are_the_ones_of_the_containerfile():
    """The steps shown as pending are the ones that the build announces, in the same order.

    Case: a step is added to the Containerfile and the panel says "step 6 of 5".
    Affects: tui.build.STEPS, resources/images/Containerfile
    How: the lines that `core` recognizes as steps, plus the download, which `core` announces.
    """
    file = Path(hdock.tui.__file__).parents[1] / "resources" / "images" / "Containerfile"
    # Without the comment that explains them.
    lines = [line for line in file.read_text(encoding="utf-8").splitlines() if line[:1] != "#"]
    found = re.findall('echo "{}(.+?)"'.format(STEP_MARKER), "\n".join(lines))
    assert ("Downloading Kali", *found) == STEPS


def test_build_is_followed_until_the_image_is_listed(core, builder):
    """The panel shows each step and the output, and at the end the image is in the list.

    Case: the build ends and nothing says so, or the new image cannot be used until a refresh.
    Affects: tui.build, tui.main_screen, tui.new_dialogs.BuildScreen
    How: a build with two steps and lines with color and with markup; `b` during it must not
        start another one; and then `n`, which must offer the new image.
    """

    async def scenario(terminal):
        assert "Building" not in terminal.text
        await terminal.press("b", "enter")
        assert builder.modes == [["light"]]
        builder.step(STEPS[0])
        builder.step(STEPS[1])
        builder.line("\x1b[31mUnpacking\x1b[0m [bold]nmap[/]")
        await terminal.shows("Unpacking [bold]nmap[/]")
        assert re.search(r"─ Building light, \d+s, step 2 of 5 ─", terminal.text)
        assert re.search(r"done +Downloading Kali +\d+s", terminal.text)
        assert re.search(r"now +Installing packages +\d+s", terminal.text)
        assert "Configuring the shell" in terminal.text
        await terminal.press("l")
        assert "Now Installing packages" in terminal.text
        assert "Unpacking" not in terminal.text
        await terminal.press("b")
        assert "Unpacking" in terminal.text
        assert builder.modes == [["light"]]
        builder.end()
        await terminal.shows("hdock:light-2026.12.24: built")
        await terminal.settle()
        assert "Built hdock:light-2026.12.24 in" in terminal.text
        assert "Cancel the build" not in terminal.text
        await terminal.press("l")
        assert "─ Last build" in terminal.text
        assert "Done hdock:light-2026.12.24 in" in terminal.text
        assert re.search(r"hdock:light-2026.12.24 +light +today 16:40", terminal.text)
        await terminal.press("n")
        assert re.search(r"●\W+hdock:light-2026.12.24 ", terminal.text)

    use(scenario)


def test_unknown_step_is_shown(core, builder):
    """A step that the TUI does not know is one more, and its name is not markup.

    Case: a program of the build writes a line like the ones of the steps and closes the TUI.
    Affects: tui.build
    How: a step with markup in its name.
    """

    async def scenario(terminal):
        await terminal.press("b", "enter")
        builder.step(STEPS[0])
        builder.step("[red]Other[/b]")
        await terminal.shows("step 2 of 6")
        assert "[red]Other[/b]" in terminal.text

    use(scenario)


def test_build_goes_on_during_a_shell(core, builder):
    """The build does not wait for the screen, which is blocked while a shell is open.

    Case: a shell is open for an hour, and on closing it the build is where it was.
    Affects: tui.build.Build, tui.flows.Flows.open_shell
    How: the simulated shell blocks the main thread until the build has ended, with more output
        than is shown at once.
    """

    def shell():
        builder.step(STEPS[0])
        for number in range(1300):
            builder.line("line {}".format(number))
        builder.end()
        # On the main thread, which here belongs to the shell.
        return build.ended.wait(10)

    async def scenario(terminal):
        nonlocal build
        core.shell = shell
        await terminal.press("b", "enter")
        build = terminal.main._build_panel.build
        await terminal.press("enter")
        assert core.calls[-1][0] == "shell"
        await terminal.shows("Built hdock:light-2026.12.24")
        # The notification covers the very last one.
        await terminal.shows("line 1298")
        assert "cut off" not in terminal.text

    build = None
    use(scenario)


def test_failed_build_shows_its_cause(core, builder):
    """If the build fails, its output unfolds with the whole error, and the TUI goes on.

    Case: the panel says that it failed, and the cause is hidden or cut at the edge.
    Affects: tui.build
    How: a failure with the output folded, with a long line in the error, at 80x24; and then
        another build, which must not show anything of the first one.
    """
    reason = "The following packages have unmet dependencies: " + "nmap " * 12 + "END"

    async def scenario(terminal):
        await terminal.press("b", "enter", "l")
        builder.step(STEPS[0])
        builder.line("E: broken")
        builder.end(PodmanError("podman build failed.\n" + reason))
        await terminal.shows("END")
        assert re.search(r"─ Failed after \d+s ─", terminal.text)
        assert "E: broken" in terminal.text
        assert "podman build failed." in terminal.text
        await terminal.press("l")
        assert re.search(r"Failed after \d+s: podman build failed\.", terminal.text)
        assert "Cancel" not in terminal.text
        await terminal.press("b", "enter")
        builder.line("second")
        await terminal.shows("second")
        assert "E: broken" not in terminal.text
        assert builder.modes == [["light"]] * 2

    use(scenario, NARROW)


def test_build_can_be_cancelled(core, builder):
    """`c` asks first, and the build stops at its next line, without an error or an image.

    Case: `c` by mistake loses several minutes, or the panel says that it was cancelled while
        Podman goes on.
    Affects: tui.build, tui.dialogs.ConfirmScreen
    How: `c` with Esc and with Enter, which must not cancel; then it is accepted, and the build
        writes its next line later.
    """

    async def scenario(terminal):
        await terminal.press("c")
        assert terminal.app.screen is terminal.main
        await terminal.press("b", "enter")
        builder.step(STEPS[0])
        await terminal.press("c", "escape")
        await terminal.press("c", "enter")
        builder.line("still going")
        await terminal.shows("still going")
        await terminal.press("c", "left", "enter")
        assert "Cancelling the build of light" in terminal.text
        assert "c Cancel" not in terminal.text
        await terminal.press("c")
        assert terminal.app.screen is terminal.main
        assert not builder.stopped
        builder.line("one more")
        await terminal.shows("Cancelled after")
        assert builder.stopped
        assert re.search(r"stop +Downloading Kali", terminal.text)
        assert terminal.app.screen is terminal.main
        assert [image.tag for image in core.images] == ["hdock:new"]
        await terminal.press("b")
        assert isinstance(terminal.app.screen, BuildScreen)

    use(scenario)


@pytest.mark.parametrize("size", [WIDE, (153, 34), (120, 26), NARROW])
def test_build_panel_fits_the_terminal(core, builder, size):
    """In every size, the build shows how to fold it and how to cancel it, and nothing is cut.

    Case: in a short terminal the keys are below the edge, and the build cannot be cancelled.
    Affects: tui.build.BuildPanel, hdock.tcss
    How: a build under way, unfolded and folded, with the focus on what gets hidden.
    """

    async def scenario(terminal):
        await terminal.press("b", "enter")
        builder.step(STEPS[0])
        builder.line("Unpacking nmap")
        await terminal.shows("Unpacking nmap")
        assert "step 1 of 5" in terminal.text
        assert "l Hide output" in terminal.text
        assert "c Cancel" in terminal.text
        assert "lab-demo" in terminal.text
        assert terminal.text.splitlines()[-1].rstrip().endswith("q Quit")
        terminal.main.query_one("#output").focus()
        await terminal.press("l")
        assert terminal.app.focused.id == "engagements"
        assert "Now Downloading Kali" in terminal.text
        assert "l Show output   c Cancel" in terminal.text
        assert terminal.text.splitlines()[-1].rstrip().endswith("q Quit")

    use(scenario, size)
