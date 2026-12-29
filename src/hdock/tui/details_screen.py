"""The form with the details of an engagement: who it is for, when, and who authorizes it."""

import asyncio
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace

from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, VerticalScroll
from textual.message import Message
from textual.suggester import Suggester
from textual.widgets import Button, Input, Label, Static

from hdock.core import metadata_changes, metadata_form, typed_paths
from hdock.core.errors import HdockError, unexpected
from hdock.core.metadata import Kind
from hdock.core.metadata_changes import Current
from hdock.core.metadata_form import Form, FormError
from hdock.tui.dialogs import ARROWS, LateScreen
from hdock.tui.widgets import is_closing

# The fields of `Form`, in order, with their names on the screen and an example of what they take.
_LAB_FIELDS = (("description", "Description", ""),)
_AUDIT_FIELDS = (
    *_LAB_FIELDS,
    ("client", "Client", ""),
    ("start", "First day", "YYYY-MM-DD"),
    ("expected_end", "Expected last day", "YYYY-MM-DD"),
    ("document", "Authorization", "Path of the signed document, which is not copied"),
    ("signer", "Who signs it", "Name and position"),
    ("emergency_contact", "Emergency contact", "Name and phone"),
    ("source_ips", "Your IPs", "Optional: the ones the client knows"),
    ("source_macs", "Your MACs", "Optional"),
)
_LABELS = {name: label for name, label, _ in _AUDIT_FIELDS}


class _PathSuggester(Suggester):
    """How a path can go on. The right arrow accepts it."""

    def __init__(self) -> None:
        # What there is on the disk can change.
        super().__init__(use_cache=False, case_sensitive=True)

    async def get_suggestion(self, value: str) -> str | None:
        if not value:
            return None
        found = await asyncio.to_thread(typed_paths.completions, value)
        if not found:
            return None
        return found[0]


class DetailsScreen(LateScreen[bool | HdockError]):
    """Returns whether something was saved or, if the file cannot be read, the reason.

    `save` receives the dialog, the file as it was read and what was typed. It must not block, and
    ends by calling `close_with` or `show_problem`: until then the dialog cannot be closed.
    """

    @dataclass
    class Loaded(Message):
        """`current` is None if it could not be read."""

        current: Current | None
        error: HdockError | None

    BINDINGS = [Binding("escape", "cancel"), *ARROWS]

    def __init__(
        self,
        engagement_id: str,
        kind: Kind,
        save: Callable[["DetailsScreen", Current, Form], None],
    ) -> None:
        super().__init__()
        self._engagement_id = engagement_id
        self._save = save
        self._fields = _LAB_FIELDS
        if kind == Kind.AUDIT:
            self._fields = _AUDIT_FIELDS
        # None until it is read: what is typed meanwhile must not reach the main screen.
        self._current: Current | None = None
        self._saving = False

    def compose(self) -> ComposeResult:
        with Container(id="details-form", classes="dialog") as dialog:
            dialog.border_title = "Details of " + self._engagement_id
            with VerticalScroll(id="fields", classes="row", can_focus=False):
                for name, label, example in self._fields:
                    suggester = None
                    if name == "document":
                        suggester = _PathSuggester()
                    with Horizontal(classes="row -tight"):
                        yield Label(label, classes="label")
                        yield Input(
                            id=name,
                            placeholder=example,
                            suggester=suggester,
                            select_on_focus=False,
                            disabled=True,
                        )
            if self._fields is _AUDIT_FIELDS:
                yield Static(
                    "What you do not know yet can be left empty until it has to start.",
                    id="advice",
                    classes="row",
                )
            with VerticalScroll(id="problem", classes="row", can_focus=False):
                yield Static(id="problem-text", markup=False)
            with Horizontal(classes="buttons"):
                yield Button("Save", id="save", classes="-primary", disabled=True)
                yield Button("Cancel", id="cancel")

    def on_mount(self) -> None:
        self.query_one("#problem").display = False
        self._read()

    @work(thread=True)
    def _read(self) -> None:
        current = None
        problem = None
        try:
            current = metadata_changes.read(self._engagement_id)
            # Raises the reason if it is damaged.
            metadata_form.of(current.engagement)
        except HdockError as error:
            problem = error
        except Exception as error:
            problem = unexpected(error)
        self.post_message(self.Loaded(current, problem))

    @on(Loaded)
    def _loaded(self, event: Loaded) -> None:
        # It may have been closed without waiting.
        if is_closing(self) or self not in self.app.screen_stack:
            return
        if event.error is not None:
            self.close_with(event.error)
            return
        self._current = event.current
        engagement = event.current.engagement
        texts = asdict(metadata_form.of(engagement))
        for field in self.query(Input):
            field.value = texts[field.id]
            field.cursor_position = len(field.value)
        document = engagement.authorization.document
        if document is not None and self._fields is _AUDIT_FIELDS:
            # Its path is not known. This is only the name of the one there is.
            self.query_one("#document", Input).placeholder = document
        self._set_saving(False)
        self.query(Input).first().focus()

    def show_problem(self, error: HdockError) -> None:
        """It could not be saved. What was typed stays, to correct it and try again."""
        self._set_saving(False)
        text = str(error)
        wrong = {}
        if isinstance(error, FormError):
            wrong = error.problems
            text = "\n".join("{}: {}".format(_LABELS[name], wrong[name]) for name in wrong)
        self.query_one("#problem-text", Static).update(text)
        self.query_one("#problem").display = True
        for field in self.query(Input):
            field.parent.query_one(Label).set_class(field.id in wrong, "-invalid")
        for name, _, _ in self._fields:
            if name in wrong:
                self.query_one("#" + name).focus()
                return
        self.query(Input).first().focus()

    @on(Input.Submitted)
    @on(Button.Pressed, "#save")
    def _submit(self) -> None:
        if self._current is None or self._saving:
            return
        typed = {field.id: field.value for field in self.query(Input)}
        form = replace(metadata_form.of(self._current.engagement), **typed)
        self.query_one("#problem").display = False
        self._set_saving(True)
        self._save(self, self._current, form)

    def _set_saving(self, saving: bool) -> None:
        self._saving = saving
        button = self.query_one("#save", Button)
        button.label = "Save"
        if saving:
            button.label = "Saving…"
        # Textual does not adjust the width on its own, and the text would be cut.
        button.refresh(layout=True)
        for widget in self.query("Input, Button"):
            widget.disabled = saving

    @on(Button.Pressed, "#cancel")
    def action_cancel(self) -> None:
        if not self._saving:
            self.dismiss(False)
