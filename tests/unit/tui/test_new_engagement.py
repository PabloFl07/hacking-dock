"""The dialog that creates an engagement."""

import re
import threading

import pytest
from driver import NARROW, use
from fake_core import built

from hdock.core import creation
from hdock.core.errors import HdockError, JournalError
from hdock.tui.new_dialogs import BuildScreen, NewScreen


def test_new_engagement_is_created_and_selected(core):
    """What is typed reaches `core`, and the new engagement ends up selected.

    Case: after creating it, Enter opens the shell of the one that was selected before.
    Affects: tui.new_dialogs.NewScreen, tui.flows, tui.main_screen
    How: an ID with the keys of the main screen, a description and Enter; the new one is not
        the first of the list, and the images were being shown at 80x24.
    """

    async def scenario(terminal):
        await terminal.press("i", "n", *"lab-qxs", "tab", *"SMB x")
        assert "~/.local/share/hdock/workspaces/lab-qxs" in terminal.text
        await terminal.press("enter")
        assert core.calls == [("create", "lab-qxs", "lab", "hdock:new", "SMB x")]
        assert terminal.app.screen is terminal.main
        assert "lab-qxs: created" in terminal.text
        assert terminal.selected == "lab-qxs"
        await terminal.press("enter")
        assert core.calls[-1][:2] == ("shell", "lab-qxs")

    use(scenario, NARROW)


@pytest.mark.parametrize("engagement_id", ["", "ab", "Lab", "lab-", "a" * 41])
def test_invalid_id_cannot_be_created(core, engagement_id):
    """With an invalid ID neither Enter nor the button do anything.

    Case: the user finds out that the ID is not valid after filling in everything.
    Affects: tui.new_dialogs.NewScreen
    How: several invalid IDs and Enter, and then one that is valid.
    """

    async def scenario(terminal):
        await terminal.press("n")
        await terminal.type(engagement_id)
        await terminal.press("enter")
        dialog = terminal.app.screen
        assert dialog.query_one("#create").disabled
        assert dialog.query_one("#rule").has_class("-invalid") == bool(engagement_id)
        assert core.calls == []
        dialog.query_one("#id").clear()
        await terminal.type("lab")
        assert not dialog.query_one("#create").disabled
        assert not dialog.query_one("#rule").has_class("-invalid")

    use(scenario)


def test_image_can_be_chosen(core):
    """The newest image is marked, the old ones carry a warning, and any can be chosen.

    Case: the engagement is created with an image that is not the one marked.
    Affects: tui.new_dialogs.NewScreen
    How: two images, one of them ten days old, which is chosen with the keyboard.
    """
    core.images.append(built("old", "2026-12-14T10:00:00+01:00"))

    async def scenario(terminal):
        await terminal.press("n", *"lab-smb", "tab", "tab", "tab")
        assert re.search(r"●\W+hdock:new +today 09:48 ", terminal.text)
        assert re.search(r"○\W+hdock:old", terminal.text)
        assert "10 days ago, rebuild it" in terminal.text
        assert terminal.text.count("rebuild it") == 1
        await terminal.press("down", "enter", "tab", "enter")
        assert core.calls == [("create", "lab-smb", "lab", "hdock:old", "")]

    use(scenario)


def test_arrows_move_between_the_fields(core):
    """The whole dialog can be used with the arrows, without the mouse or Tab.

    Case: the arrows go round the image list and never leave it, or change the image on the way.
    Affects: tui.new_dialogs.NewScreen
    How: down from the ID to the last button and back up, through the types and two images;
        then the second image is chosen on the way to Create.
    """
    core.images.append(built("old", "2026-12-14T10:00:00+01:00"))

    async def scenario(terminal):
        def place():
            focused = terminal.app.focused
            if focused.id not in ("kind", "image"):
                return focused.id
            return focused.query_one(".-selected").label.plain.split()[0]

        await terminal.press("n", *"lab-smb")
        way = ["id", "text", "lab", "audit", "hdock:new", "hdock:old", "create", "cancel"]
        for expected in way[1:]:
            await terminal.press("down")
            assert place() == expected
        assert terminal.app.screen.query_one("#image").pressed_index == 0
        await terminal.press("left")
        assert place() == "create"
        await terminal.press("right")
        assert place() == "cancel"
        for expected in reversed(way[:-1]):
            await terminal.press("up")
            assert place() == expected
        await terminal.press(*["down"] * 5, "space", "down", "enter")
        assert core.calls == [("create", "lab-smb", "lab", "hdock:old", "")]

    use(scenario)


def test_failed_creation_keeps_what_was_typed(core):
    """The error is shown inside the dialog, and it can be corrected and tried again.

    Case: the ID already exists and the description has to be typed again.
    Affects: tui.new_dialogs.NewScreen, tui.flows.Flows.create
    How: a creation that fails, a digit added to the ID and another attempt that works. The
        engagement that already had the ID must not look as if it were being created.
    """
    core.action_error = HdockError("The workspace [b]lab-web[/] already exists.")

    async def scenario(terminal):
        await terminal.press("n", *"lab-web", "tab", *"SMB", "enter")
        assert "The workspace [b]lab-web[/] already exists." in terminal.text
        assert "creating…" not in terminal.text
        core.action_error = None
        await terminal.press("2")
        assert "already exists" not in terminal.text
        await terminal.press("enter")
        assert core.calls[-1] == ("create", "lab-web2", "lab", "hdock:new", "SMB")
        assert terminal.selected == "lab-web2"

    use(scenario)


def test_creation_without_a_record_is_shown(core, monkeypatch):
    """If it is created but not logged, closing the dialog shows it in the list.

    Case: the dialog says that it failed, and the engagement exists without the user knowing.
    Affects: tui.main_screen
    How: a creation that adds the engagement and then fails to log it; the dialog is cancelled.
    """

    async def scenario(terminal):
        create = core.create

        def unlogged(*values):
            create(*values)
            raise JournalError("The action create was done, but it was not logged.")

        monkeypatch.setattr(creation, "create", unlogged)
        await terminal.press("n", *"new-lab", "enter")
        assert "it was not logged" in terminal.text
        await terminal.press("escape")
        assert "new-lab" in terminal.text

    use(scenario)


def test_dialog_stays_while_creating(core, monkeypatch):
    """While it is being created, the dialog says so and cannot be closed or repeated.

    Case: a second Enter tries to create it twice, and the error hides that it was created.
    Affects: tui.new_dialogs.NewScreen
    How: a creation that does not end until Enter and Esc have been pressed.
    """
    release = threading.Event()
    create = core.create

    def slow(*values):
        release.wait(10)
        create(*values)

    monkeypatch.setattr(creation, "create", slow)

    async def scenario(terminal):
        await terminal.press("n", *"new-lab")
        await terminal.pilot.press("enter")
        await terminal.pilot.pause()
        assert "Creating…" in terminal.text
        await terminal.pilot.press("enter", "escape")
        assert isinstance(terminal.app.screen, NewScreen)
        release.set()
        await terminal.settle()
        assert terminal.app.screen is terminal.main
        assert [call[0] for call in core.calls] == ["create"]

    try:
        use(scenario)
    finally:
        release.set()


def test_dialog_can_be_cancelled(core):
    """Esc and Cancel close the dialog without creating anything.

    Case: Esc with a valid ID creates the engagement.
    Affects: tui.new_dialogs.NewScreen
    How: a valid ID and each way of cancelling.
    """

    async def scenario(terminal):
        await terminal.press("n", *"new-lab", "escape")
        assert terminal.app.screen is terminal.main
        await terminal.press("n", *"new-lab")
        await terminal.pilot.click("#cancel")
        await terminal.settle()
        assert terminal.app.screen is terminal.main
        assert core.calls == []

    use(scenario)


def test_creation_needs_an_image(core, builder):
    """Without images, the dialog offers to build one, or says that one is on its way.

    Case: the dialog opens with an empty list, and creating fails with a Python error.
    Affects: tui.main_screen, tui.dialogs.ConfirmScreen, tui.dialogs.NoticeScreen
    How: `n` without images, building from there, and `n` again during the build.
    """
    core.images = []

    async def scenario(terminal):
        await terminal.press("n")
        assert "There are no images, and an engagement needs one." in terminal.text
        await terminal.press("escape")
        assert terminal.app.screen is terminal.main
        await terminal.press("n", "enter")
        assert isinstance(terminal.app.screen, BuildScreen)
        await terminal.press("enter")
        await terminal.press("n")
        assert "Wait for the build to end." in terminal.text
        await terminal.press("enter")
        assert terminal.app.screen is terminal.main

    use(scenario)


def test_creation_dialog_fits_the_smallest_terminal(core):
    """With many images, a long ID and a long error, the buttons are still on the screen.

    Case: after a month of builds, the button to create is below the end of the screen.
    Affects: tui.new_dialogs.NewScreen, hdock.tcss
    How: twenty images, an ID of 40 characters and an error of ten lines, at 80x24.
    """
    core.images = [built("image-{}".format(n), "2026-12-24T09:48:00+01:00") for n in range(20)]
    core.action_error = HdockError("\n".join(["reason"] * 10))

    async def scenario(terminal):
        await terminal.press("n")
        await terminal.type("a" * 40)
        await terminal.press("enter")
        assert "reason" in terminal.text
        assert re.search(r"Create +Cancel", terminal.text)
        assert "─ New engagement" in terminal.text
        assert terminal.text.splitlines()[-1].startswith("╰")

    use(scenario, NARROW)
