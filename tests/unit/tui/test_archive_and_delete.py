"""Archiving and deleting from the TUI."""

import re
import threading
from dataclasses import replace

import pytest
from driver import NARROW, use
from fake_core import engagement

from hdock.core import workspaces
from hdock.core.errors import HdockError
from hdock.core.inventory import State
from hdock.tui.delete_dialogs import ArchivedScreen, DeleteScreen
from hdock.tui.dialogs import ErrorScreen
from hdock.tui.new_dialogs import NewScreen


@pytest.mark.parametrize("typed", ["", "lab-we", "LAB-WEB", "lab-web ", "lab-web2", "lab-demo"])
def test_nothing_is_deleted_without_the_exact_name(core, typed):
    """With anything but the exact name, Enter keeps the engagement and the button is disabled.

    Case: the data of an engagement is lost with a typo or by pressing Enter.
    Affects: tui.delete_dialogs.DeleteScreen, tui.flows
    How: names that are almost the right one, with the button, with Enter and with Esc.
    """

    async def scenario(terminal):
        for way in ("click", "enter", "escape"):
            await terminal.press("k", "j", "d")
            dialog = terminal.app.screen
            await terminal.type(typed)
            assert dialog.query_one("#confirm").disabled
            if way == "click":
                await terminal.pilot.click("#confirm")
                assert terminal.app.screen is dialog
                await terminal.press("escape")
            else:
                await terminal.press(way)
            assert terminal.app.screen is terminal.main
        assert core.calls == []
        assert len(core.statuses) == 2

    use(scenario)


@pytest.mark.parametrize("way", ["enter", "click"])
def test_engagement_is_deleted_with_its_name(core, way):
    """The dialog shows what would be lost, and with the exact name it is deleted.

    Case: the dialog shows the data of another engagement, or the deleted one is still listed.
    Affects: tui.delete_dialogs.DeleteScreen, tui.flows
    How: the second one of the list, with Enter and with the button.
    """

    async def scenario(terminal):
        await terminal.press("j", "d")
        text = terminal.text
        assert "─ Delete lab-web ─" in text
        for name, value in (
            ("Created", "3 days ago"),
            ("Last change", "1 hour ago"),
            ("Contents", "23 files, 4.1 MB"),
            ("Directory", "~/.local/share/hdock/workspaces/lab-web"),
            ("Container", "stopped"),
        ):
            assert re.search("{} +{}".format(name, value), text)
        assert "Anything in the container outside /workspace is lost" in text
        await terminal.type("lab-web")
        if way == "enter":
            await terminal.press("enter")
        else:
            await terminal.pilot.click("#confirm")
            await terminal.settle()
        assert core.calls == [("delete", "lab-web")]
        assert "lab-web: deleted" in terminal.text
        assert terminal.selected == "lab-demo"
        assert "2026-12-23" in terminal.text

    use(scenario)


@pytest.mark.parametrize(
    ("state", "container", "archive"),
    [
        (State.RUNNING, True, False),
        (State.STOPPED, True, True),
        (State.NO_CONTAINER, False, True),
    ],
)
def test_delete_dialog_depends_on_the_container(core, state, container, archive):
    """The container is only mentioned if there is one, and a running one cannot be archived.

    Case: "Archive first" on a running engagement always ends in an error.
    Affects: tui.delete_dialogs.DeleteScreen
    How: each state that has a workspace.
    """
    core.statuses = [engagement("lab-web", state)]

    async def scenario(terminal):
        await terminal.press("d")
        assert ("outside /workspace" in terminal.text) == container
        assert bool(re.search(r"Container +" + state.value, terminal.text)) == container
        assert ("Archive first" in terminal.text) == archive

    use(scenario)


def test_delete_dialog_opens_before_checking(core, monkeypatch):
    """The dialog opens at once, but deletes nothing until it knows that it can.

    Case: the check takes two seconds, and the name typed meanwhile reaches the main screen,
        where its `x` stops the container.
    Affects: tui.delete_dialogs.DeleteScreen
    How: a check that does not end until the exact name and Enter have been typed.
    """
    release = threading.Event()
    check = core.check_deletable

    def slow(engagement_id):
        release.wait(10)
        return check(engagement_id)

    monkeypatch.setattr(workspaces, "check_deletable", slow)
    core.statuses = [engagement("lab-x", State.RUNNING)]

    async def scenario(terminal):
        await terminal.pilot.press("d", *"lab-x", "enter")
        dialog = terminal.app.screen
        assert isinstance(dialog, DeleteScreen)
        assert dialog.query_one("#confirm").disabled
        assert core.calls == []
        release.set()
        await terminal.settle()
        assert "23 files" in terminal.text
        assert not dialog.query_one("#confirm").disabled
        await terminal.press("enter")
        assert core.calls == [("delete", "lab-x")]

    try:
        use(scenario)
    finally:
        release.set()


def test_check_that_ends_at_once(core, monkeypatch):
    """The result of the check is shown even if it is ready before anything else happens.

    Case: a small workspace is measured before the dialog is drawn, and the TUI closes.
    Affects: tui.delete_dialogs.DeleteScreen
    How: a check without a thread, which answers in the same call that asks for it.
    """

    def check(self):
        self._check_ended(self.Checked(core.check_deletable("lab-demo"), None))

    monkeypatch.setattr(DeleteScreen, "_check", check)

    async def scenario(terminal):
        await terminal.press("d")
        assert "23 files, 4.1 MB" in terminal.text

    use(scenario)


@pytest.mark.parametrize("error", [None, HdockError("too late")])
def test_check_that_ends_after_closing_the_dialog(core, monkeypatch, error):
    """If the dialog is closed before the check ends, its result is ignored.

    Case: the error of a check that no longer matters closes the dialog opened afterwards.
    Affects: tui.delete_dialogs.DeleteScreen
    How: a check that ends after Esc, with an error or without it, with the creation dialog open.
    """
    release = threading.Event()

    core.check_error = error
    check = core.check_deletable

    def slow(engagement_id):
        release.wait(10)
        return check(engagement_id)

    monkeypatch.setattr(workspaces, "check_deletable", slow)

    async def scenario(terminal):
        await terminal.pilot.press("d", "escape", "n")
        release.set()
        await terminal.settle()
        assert isinstance(terminal.app.screen, NewScreen)
        assert "too late" not in terminal.text

    try:
        use(scenario)
    finally:
        release.set()


def test_what_cannot_be_deleted_says_why(core):
    """If `core` refuses, its whole message is shown, and nothing is deleted.

    Case: the dialog stays with "…" for ever, without saying that there are locked files.
    Affects: tui.delete_dialogs.DeleteScreen, tui.flows
    How: a refusal with the commands that fix it.
    """
    core.check_error = HdockError("There are files your user cannot delete:\n  chmod -R u+rwX /w")

    async def scenario(terminal):
        await terminal.press("d")
        assert isinstance(terminal.app.screen, ErrorScreen)
        assert "chmod -R u+rwX /w" in terminal.text
        await terminal.press("escape")
        assert terminal.app.screen is terminal.main
        assert core.calls == []

    use(scenario)


@pytest.mark.parametrize(
    "status",
    [
        engagement("lab-web", State.NO_WORKSPACE),
        replace(engagement("lab-web", State.NO_WORKSPACE), foreign=True),
        replace(engagement("lab-web", State.STOPPED), mismatched=True),
        replace(engagement("lab-web", State.RUNNING), mismatched=True),
    ],
)
def test_data_of_others_is_never_deleted(core, status):
    """If the directory is missing or is not the container's, only the container is deleted.

    Case: the files of another engagement, or of the user, are deleted with the container.
    Affects: tui.detail.only_container, tui.flows.Flows.delete
    How: each case; Enter, Esc, and then accepting.
    """
    core.statuses = [status]

    async def scenario(terminal):
        assert "Delete the container" in terminal.text
        for key in ("enter", "escape"):
            await terminal.press("d", key)
            assert terminal.app.screen is terminal.main
            assert core.calls == []
        await terminal.press("d", "left", "enter")
        assert core.calls == [("remove_container", "lab-web")]
        assert "lab-web: container deleted" in terminal.text

    use(scenario)


def test_archive_shows_where_it_is_and_what_it_lacks(core):
    """After archiving, a dialog shows the path, the digest and what is not in the zip.

    Case: something is deleted because it was archived, and the zip did not have it.
    Affects: tui.flows.Flows.archive, tui.delete_dialogs.ArchivedScreen
    How: a zip that lacks a file with markup in its name and has another one renamed; Enter
        closes and deletes nothing, and the other button asks for the name, without offering to
        archive again.
    """
    core.skipped = ("lab-web/[red]a.sock",)
    core.renamed = (r"lab-web/b\xe9",)

    async def scenario(terminal):
        await terminal.press("j", "a")
        for expected in (
            "/zips/lab-web.zip",
            "9f" * 32,
            "not encrypted",
            "lab-web/[red]a.sock",
            r"lab-web/b\xe9",
        ):
            assert expected in terminal.text
        await terminal.press("enter")
        assert terminal.app.screen is terminal.main
        assert "archiving…" not in terminal.text
        await terminal.press("a")
        await terminal.pilot.click("#yes")
        await terminal.settle()
        assert isinstance(terminal.app.screen, DeleteScreen)
        assert "Archive first" not in terminal.text
        await terminal.press("enter")
        assert [call[0] for call in core.calls] == ["archive", "archive"]

    use(scenario)


def test_archive_first_and_then_delete(core):
    """From the delete dialog it can be archived first, and the name is still needed.

    Case: archiving first deletes at the end without asking, or forgets about deleting.
    Affects: tui.flows, tui.delete_dialogs
    How: with the exact name already typed before choosing to archive.
    """

    async def scenario(terminal):
        await terminal.press("j", "d")
        await terminal.type("lab-web")
        await terminal.pilot.click("#archive")
        await terminal.settle()
        assert isinstance(terminal.app.screen, ArchivedScreen)
        assert core.calls == [("archive", "lab-web")]
        await terminal.press("right", "enter")
        dialog = terminal.app.screen
        assert isinstance(dialog, DeleteScreen)
        assert dialog.query_one("#confirm").disabled
        await terminal.type("lab-web")
        await terminal.press("enter")
        assert core.calls == [("archive", "lab-web"), ("delete", "lab-web")]
        assert "lab-web: deleted" in terminal.text

    use(scenario)


@pytest.mark.parametrize("key", ["a", "d"])
def test_failed_archive_or_deletion_is_shown(core, key):
    """The error is shown whole, and the engagement can be used again.

    Case: the zip fails, and the dialog says that it is archived.
    Affects: tui.flows
    How: a failure in each action; afterwards, the engagement can be started.
    """
    core.action_error = HdockError("No space left.\nThe workspace has not changed.")

    async def scenario(terminal):
        await terminal.press("j", key)
        if key == "d":
            await terminal.type("lab-web")
            await terminal.press("enter")
        assert isinstance(terminal.app.screen, ErrorScreen)
        assert "The workspace has not changed." in terminal.text
        await terminal.press("escape")
        core.action_error = None
        await terminal.press("s")
        assert core.calls[-1] == ("start", "lab-web")

    use(scenario)


def test_archive_and_delete_dialogs_fit_the_smallest_terminal(core):
    """With the longest ID and many items out of the zip, the buttons are on the screen.

    Case: at 80x24 the button to keep the engagement is below the edge.
    Affects: tui.delete_dialogs, hdock.tcss
    How: an ID of 40 characters and thirty items of each kind.
    """
    name = "a" * 40
    core.statuses = [engagement(name)]
    core.skipped = tuple("{}/run/{}".format(name, number) for number in range(30))
    core.renamed = core.skipped

    async def scenario(terminal):
        await terminal.press("a")
        assert re.search(r"Close +Delete the engagement", terminal.text)
        assert "9f" * 32 in terminal.text
        await terminal.press("escape", "d")
        assert re.search(r"Delete +Archive first +Keep it", terminal.text)
        assert "─ Delete aaa" in terminal.text

    use(scenario, NARROW)
