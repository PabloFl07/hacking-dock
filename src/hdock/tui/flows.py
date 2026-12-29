"""What is done with an engagement, step by step: the question, the action and how it ended."""

import threading
from collections.abc import Callable
from contextvars import copy_context
from functools import partial
from pathlib import PurePath
from typing import TYPE_CHECKING

from hdock.core import creation, engagements, files, host, workspaces
from hdock.core.engagements import ActionResult
from hdock.core.errors import HdockError, unexpected
from hdock.core.metadata import AuditDetails, Kind
from hdock.core.safe_text import printable
from hdock.tui import terminal
from hdock.tui.actions import Action
from hdock.tui.delete_dialogs import ArchivedScreen, DeleteAnswer, DeleteScreen
from hdock.tui.detail import Row, only_container
from hdock.tui.dialogs import ConfirmScreen
from hdock.tui.files_screen import FilesScreen
from hdock.tui.new_dialogs import New, NewScreen
from hdock.tui.preparation import Preparation
from hdock.tui.widgets import short_path

if TYPE_CHECKING:
    from hdock.tui.main_screen import MainScreen


class Flows:
    """`main` opens the dialogs, and is told about what begins, what ends and what fails."""

    def __init__(self, main: "MainScreen") -> None:
        self._main = main
        self._preparation = Preparation(main)
        # The folders that are being opened, each one with its engagement.
        self._opening: set[tuple[str, PurePath]] = set()

    def start(self, row: Row) -> None:
        engagement_id = row.status.id
        tell = self._change_reporter("running", "was already running")

        def report(action: Action) -> None:
            if action.error is None:
                tell(action)
                return
            # It ended, so that it can be tried again without waiting for another read.
            self._main.forget(action)
            self._preparation.solve(engagement_id, action.error, partial(self.start, row))

        self._main.begin(Action(engagement_id, "starting", engagements.start, report))

    def stop(self, row: Row) -> None:
        report = self._change_reporter("stopped", "was already stopped")
        self._main.begin(Action(row.status.id, "stopping", engagements.stop, report))

    def open_shell(self, row: Row) -> None:
        """Lends the terminal to the shell. It blocks the TUI, not the threads."""
        engagement_id = row.status.id
        result = None
        problem = None
        with self._main.app.suspend():
            try:
                result = terminal.open_shell(engagement_id)
            except HdockError as error:
                problem = error
        self._main.measure_again()
        if problem is not None:
            self._preparation.solve(engagement_id, problem, partial(self.open_shell, row))
            return
        if result.warning is not None:
            self._main.warn(result.warning)
        if not result.running:
            self._main.warn(
                "{}: the session was cut off: the container is no longer running.".format(
                    engagement_id
                )
            )
        self._main.reload_now()

    def edit_details(self, row: Row) -> None:
        # Without them, the file is damaged, and the dialog says it.
        kind = Kind.LAB
        if row.status.engagement is not None:
            kind = row.status.engagement.kind
        self._preparation.edit_details(row.status.id, kind)

    def show_scope(self, row: Row) -> None:
        self._preparation.show_scope(row.status.id)

    def show_files(self, row: Row) -> None:
        def closed(error: HdockError | None) -> None:
            if error is not None:
                self._main.show_error(str(error))

        self._main.app.push_screen(
            FilesScreen(row.status.id, row.directory, partial(self.open_folder, row)), closed
        )

    def open_folder(self, row: Row, folder: PurePath = files.ROOT) -> None:
        """The one of the engagement, or one inside it.

        It is not an `Action`: it changes nothing, so the engagement can be used meanwhile.
        """
        engagement_id = row.status.id
        name = "its folder"
        if folder != files.ROOT:
            name = printable(str(folder))
        opening = (engagement_id, folder)
        # Holding the key down would open one window after another.
        if opening in self._opening:
            return
        self._opening.add(opening)

        def run() -> None:
            try:
                host.open_folder(files.folder_path(engagement_id, folder))
            except HdockError as error:
                self._main.post_message(self._main.NotOpened(error))
            except Exception as error:
                self._main.post_message(self._main.NotOpened(unexpected(error)))
            finally:
                self._opening.discard(opening)

        self._main.notify("{}: opening {}".format(engagement_id, name), markup=False)
        # On quitting nobody waits for it: by then the program is already on its own.
        threading.Thread(target=copy_context().run, args=(run,), daemon=True).start()

    def create(self, dialog: NewScreen, new: New) -> None:
        """What the dialog asks for. It stays open until the engagement is created."""
        audit = None
        if new.kind == Kind.AUDIT:
            # Its details are asked for once it is created.
            audit = AuditDetails()

        def operation(engagement_id: str) -> ActionResult:
            creation.create(engagement_id, new.image, new.description, audit)
            return ActionResult(changed=True)

        def report(action: Action) -> None:
            if action.error is not None:
                # If the ID was taken, the engagement that has it is not being created.
                self._main.forget(action)
                dialog.show_problem(str(action.error))
            else:
                dialog.close_with(new)

        self._main.begin(Action(new.engagement_id, "creating", operation, report))

    def created(self, new: New) -> None:
        """Goes on with what an audit still needs."""
        if new.kind == Kind.AUDIT:
            self._preparation.edit_details(new.engagement_id, new.kind)

    def archive(self, row: Row) -> None:
        engagement_id = row.status.id

        def report(action: Action) -> None:
            if action.error is not None:
                self._main.show_error(str(action.error))
                return
            # It has changed nothing, so there is no need to wait for another read.
            self._main.forget(action)
            now = self._main.find(engagement_id)
            deletable = now is not None and not only_container(now.status)
            path = short_path(action.result.path)

            def closed(delete: bool | None) -> None:
                if delete:
                    self._delete_data(now, archived=True)

            self._main.app.push_screen(
                ArchivedScreen(engagement_id, action.result, path, deletable), closed
            )

        self._main.begin(Action(engagement_id, "archiving", workspaces.archive, report))

    def delete(self, row: Row) -> None:
        if only_container(row.status):
            self.delete_container(row)
        else:
            self._delete_data(row, archived=False)

    def _delete_data(self, row: Row, archived: bool) -> None:
        def closed(answer: DeleteAnswer | HdockError | None) -> None:
            if isinstance(answer, HdockError):
                self._main.show_error(str(answer))
            elif answer == DeleteAnswer.DELETE:
                report = self._change_reporter("deleted", "deleted")
                self._main.begin(Action(row.status.id, "deleting", _delete, report))
            elif answer == DeleteAnswer.ARCHIVE:
                self.archive(row)

        self._main.app.push_screen(DeleteScreen(row.status, row.directory, archived), closed)

    def delete_container(self, row: Row) -> None:
        engagement_id = row.status.id

        def closed(accepted: bool | None) -> None:
            if accepted:
                report = self._change_reporter("container deleted", "had no container already")
                self._main.begin(
                    Action(engagement_id, "deleting", engagements.remove_container, report)
                )

        self._main.app.push_screen(
            ConfirmScreen(
                "Delete the container of " + engagement_id,
                "Anything in the container outside /workspace will be lost. "
                "No directory is touched.",
                "Delete the container",
                "Keep it",
                danger=True,
            ),
            closed,
        )

    def _change_reporter(self, done: str, unchanged: str) -> Callable[[Action], None]:
        """For the actions on an engagement of the list. `unchanged` is for when it already was."""

        def report(action: Action) -> None:
            if action.error is not None:
                self._main.show_error(str(action.error))
                return
            text = unchanged
            if action.result.changed:
                text = done
            self._main.notify("{}: {}".format(action.engagement_id, text), markup=False)
            if action.result.warning is not None:
                self._main.warn(action.result.warning)
            self._main.reload_now()

        return report


def _delete(engagement_id: str) -> ActionResult:
    workspaces.delete(engagement_id)
    return ActionResult(changed=True)
