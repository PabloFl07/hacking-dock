"""What has to be right before working: the details, the scope, and what prevents starting."""

from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING

from hdock.core import metadata, metadata_form, readiness, scope, scope_draft
from hdock.core.engagements import ActionResult
from hdock.core.errors import HdockError, unexpected
from hdock.core.metadata import Kind
from hdock.core.metadata_changes import Current
from hdock.core.metadata_form import Form
from hdock.core.readiness import NotReadyError, UnrecordedScopeError
from hdock.core.scope import Checked
from hdock.core.scope_draft import Draft
from hdock.tui import terminal
from hdock.tui.actions import Action
from hdock.tui.details_screen import DetailsScreen
from hdock.tui.dialogs import ErrorScreen, MessageScreen
from hdock.tui.scope_screens import ScopeChangeScreen, ScopeScreen

if TYPE_CHECKING:
    from hdock.tui.main_screen import MainScreen


class Preparation:
    """`main` opens the dialogs, and is told about what begins, what ends and what fails."""

    def __init__(self, main: "MainScreen") -> None:
        self._main = main

    def edit_details(self, engagement_id: str, kind: Kind) -> None:
        self._main.app.push_screen(
            DetailsScreen(engagement_id, kind, partial(self._save_details, engagement_id)),
            self._closed,
        )

    def show_scope(self, engagement_id: str) -> None:
        self._main.app.push_screen(
            ScopeScreen(engagement_id, partial(self._edit_scope, engagement_id)), self._closed
        )

    def solve(self, engagement_id: str, error: HdockError, again: Callable[[], None]) -> None:
        """After failing to start it: what can be solved here, is. `again` tries it once more."""
        if isinstance(error, UnrecordedScopeError):
            self._ask_reason(engagement_id, error, again)
        elif isinstance(error, NotReadyError):
            self._show_problems(engagement_id, error)
        else:
            self._main.show_error(str(error))

    def _closed(self, result: bool | HdockError | None) -> None:
        if isinstance(result, HdockError):
            self._main.show_error(str(result))
        else:
            # Even if nothing was saved: it may have changed while the dialog was open.
            self._main.reload_now()

    def _save_details(
        self, engagement_id: str, dialog: DetailsScreen, current: Current, form: Form
    ) -> None:
        """What the dialog asks for. It stays open until the details are saved."""

        def operation(engagement_id: str) -> ActionResult:
            saved = metadata_form.save(current, form)
            return ActionResult(saved.changed, saved.warning)

        def report(action: Action) -> None:
            self._main.forget(action)
            if action.error is not None:
                dialog.show_problem(action.error)
                return
            dialog.close_with(action.result.changed)
            if action.result.changed:
                self._main.notify("{}: details saved".format(engagement_id), markup=False)
            if action.result.warning is not None:
                self._main.warn(action.result.warning)

        self._main.begin(Action(engagement_id, "saving", operation, report))

    def _show_problems(self, engagement_id: str, error: NotReadyError) -> None:
        validation = error.validation
        files = {problem.file for problem in validation.problems}
        choices = {}
        if metadata.FILE_NAME in files:
            choices["details"] = "Edit its details"
        if scope.FILE_NAME in files:
            choices["scope"] = "See its scope"

        def closed(choice: str | None) -> None:
            if choice == "details":
                kind = Kind.LAB
                if validation.engagement is not None:
                    kind = validation.engagement.kind
                self.edit_details(engagement_id, kind)
            elif choice == "scope":
                self.show_scope(engagement_id)
            else:
                self._main.reload_now()

        self._main.app.push_screen(
            MessageScreen(
                engagement_id + " is not ready",
                "Fix this first:\n" + validation.summary,
                choices=choices,
            ),
            closed,
        )

    def _ask_reason(
        self, engagement_id: str, error: UnrecordedScopeError, again: Callable[[], None]
    ) -> None:
        change = error.change

        def record(reason: str, engagement_id: str) -> ActionResult:
            status = readiness.record_scope(engagement_id, reason, expected=change.sha256)
            return ActionResult(changed=True, warning=status.warning)

        def report(action: Action) -> None:
            self._main.forget(action)
            if action.error is not None:
                self._main.show_error(str(action.error))
                return
            if action.result.warning is not None:
                self._main.warn(action.result.warning)
            again()

        def closed(reason: str | None) -> None:
            if reason is None:
                self._main.reload_now()
                return
            self._main.begin(Action(engagement_id, "recording", partial(record, reason), report))

        self._main.app.push_screen(
            ScopeChangeScreen(
                "The scope of {} has changed".format(engagement_id),
                change,
                missing="",
                accept="Record it and go on",
                reject="Cancel",
            ),
            closed,
        )

    async def _edit_scope(self, engagement_id: str) -> None:
        """In a worker, because the private copy has to outlive several dialogs."""
        try:
            with scope_draft.open_draft(engagement_id) as draft:
                await self._edit_and_save(engagement_id, draft)
        except HdockError as error:
            await self._main.app.push_screen_wait(ErrorScreen(str(error)))
        except Exception as error:
            await self._main.app.push_screen_wait(ErrorScreen(str(unexpected(error))))

    async def _edit_and_save(self, engagement_id: str, draft: Draft) -> None:
        checked = await self._edit_until_valid(engagement_id, draft)
        if checked is None:
            self._main.notify("{}: nothing was saved".format(engagement_id), markup=False)
            return
        change = draft.change(checked.content)
        if change is None and not draft.is_modified(checked.content):
            self._main.notify("{}: the scope has not changed".format(engagement_id), markup=False)
            return
        reason = await self._main.app.push_screen_wait(
            ScopeChangeScreen(
                "Save the scope of " + engagement_id,
                change,
                missing=checked.report.listing,
                accept="Save",
                reject="Discard",
            )
        )
        if reason is None:
            self._main.notify("{}: nothing was saved".format(engagement_id), markup=False)
            return
        warning = draft.save(checked.content, change, reason or None)
        self._main.notify("{}: scope saved".format(engagement_id), markup=False)
        if warning is not None:
            self._main.warn(warning)

    async def _edit_until_valid(self, engagement_id: str, draft: Draft) -> Checked | None:
        """What is missing in an audit can wait. None if what was typed is discarded."""
        while True:
            problem = None
            with self._main.app.suspend():
                # An error that left this block would leave the TUI without the terminal.
                try:
                    terminal.edit(draft)
                except HdockError as error:
                    problem = error
            if problem is not None:
                raise problem
            checked = draft.check()
            if not checked.has_mistakes:
                return checked
            choice = await self._main.app.push_screen_wait(
                MessageScreen(
                    "The scope of {} is wrong".format(engagement_id),
                    "It cannot be saved like this:\n{}\n\n"
                    "If you discard it, what you typed is lost.".format(checked.report.listing),
                    choices={"back": "Back to the editor"},
                    close="Discard",
                )
            )
            if choice is None:
                return None
