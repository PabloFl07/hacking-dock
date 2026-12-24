"""Reference for design A, "Panels", with invented data. It never calls Podman or `hdock.core`.

    uv run --with textual python app.py

It fixes the layout, the colors, the keys and how a build reaches the screen. It is not the TUI:
what each action has to do for real is in `tui.md`.
"""

import re
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

import fake
from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.content import Content
from textual.screen import ModalScreen, Screen
from textual.theme import Theme
from textual.widgets import Button, DataTable, Input, Label, RadioButton, RadioSet, RichLog, Static

THEME = Theme(
    name="hdock",
    dark=True,
    primary="#83a598",
    accent="#fabd2f",
    background="#282828",
    surface="#3c3836",
    panel="#3c3836",
    foreground="#fbf1c7",
    success="#b8bb26",
    warning="#fe8019",
    error="#fb4934",
    variables={
        "muted": "#bdae93",
        "dim": "#a89984",
        "line": "#665c54",
        "selection": "#83a598",
        "on-selection": "#1d2021",
        "surface-high": "#504945",
        "dialog": "#32302f",
        "scrim": "#1d2021",
    },
)

# Color and weight of each state. Always next to its name: the color is never the only clue.
STATE_STYLES = {
    "running": "bold $success",
    "stopped": "$muted",
    "no container": "$warning",
    "no workspace": "$error",
}

# What can be done in each state: key, text and action. Enter comes first if it applies.
ACTIONS = {
    "running": (
        ("Enter", "Open a shell", "shell"),
        ("x", "Stop, closing its shells", "stop"),
        ("d", "Delete", "delete"),
    ),
    "stopped": (
        ("Enter", "Start and open a shell", "shell"),
        ("s", "Start only", "start"),
        ("a", "Archive to a zip", "archive"),
        ("d", "Delete", "delete"),
    ),
    "no container": (("a", "Archive to a zip", "archive"), ("d", "Delete", "delete")),
    "no workspace": (("d", "Delete the container", "delete"),),
}

WARNINGS = {
    "no container": "Its container cannot be created again, but its files are kept. "
    "To go on, create an engagement with another ID.",
    "no workspace": "Its workspace is missing: only the container is left.",
}

BUILD_NOTE = "You can keep working. The image appears in the list only if every step succeeds."

ID_PATTERN = re.compile(r"[a-z0-9][a-z0-9-]{1,38}[a-z0-9]")


def elapsed_text(seconds: float) -> str:
    minutes, rest = divmod(int(seconds), 60)
    if minutes:
        return "{}m {}s".format(minutes, rest)
    return "{}s".format(rest)


class BuildCancelledError(Exception):
    """Raised inside `on_line`, which is how `core` learns that it has to stop Podman."""


@dataclass
class Build:
    """State of a build, shared by its thread, which writes, and the screen, which reads.

    The thread never waits for the screen. If it did, the build would stall while a shell is
    open, because Textual is suspended during that time.
    """

    lines: deque[str] = field(default_factory=deque)
    # Name of each step that has started, and when.
    steps: list[tuple[str, float]] = field(default_factory=list)
    started: float = field(default_factory=time.monotonic)
    ended: float | None = None
    result: str = ""
    error: str = ""
    cancelled: bool = False

    def on_step(self, name: str) -> None:
        self._check()
        self.steps.append((name, time.monotonic()))

    def on_line(self, line: str) -> None:
        self._check()
        self.lines.append(line)

    def _check(self) -> None:
        if self.cancelled:
            raise BuildCancelledError

    @property
    def elapsed(self) -> float:
        end = self.ended
        if end is None:
            end = time.monotonic()
        return end - self.started


class Table(DataTable):
    """A table with a row cursor. Enter opens a shell, so it does not select."""

    BINDINGS = [Binding("j", "cursor_down", show=False), Binding("k", "cursor_up", show=False)]

    def __init__(self, title: str, columns: tuple[tuple[str, int], ...], **options: str) -> None:
        super().__init__(cursor_type="row", classes="panel", **options)
        self.border_title = title
        for name, width in columns:
            self.add_column(name, width=width, key=name)


class EngagementsTable(Table):
    # Not DataTable's own selection: a click on the selected row also triggers that one.
    BINDINGS = [Binding("enter", "screen.shell", show=False)]


class ImagesTable(Table):
    """Without the focus it shows no cursor: nothing depends on its row."""

    def on_mount(self) -> None:
        self.show_cursor = False

    def on_focus(self) -> None:
        self.show_cursor = True

    def on_blur(self) -> None:
        self.show_cursor = False


class KeyHint(Static):
    """A key and what it does. It can also be clicked.

    It is not a `[@click]` link because Textual gives those a color and an underline of its own.
    """

    def __init__(self, key: str, label: str, action: str, width: int = 0) -> None:
        super().__init__("[bold $accent]{}[/] {}".format(key.ljust(width), label))
        self._action = action

    async def on_click(self) -> None:
        await self.screen.run_action(self._action)


class ImageButton(RadioButton):
    """Tells the chosen one apart by its shape, not only by its color."""

    @property
    def BUTTON_INNER(self) -> str:  # noqa: N802
        if self.value:
            return "●"
        return "○"


class Fact(Horizontal):
    def __init__(self, name: str, value: str | Content, classes: str = "") -> None:
        super().__init__(classes="fact " + classes)
        self._texts = (name, value)

    def compose(self) -> ComposeResult:
        yield Label(self._texts[0], classes="name")
        # Data is never markup: `engagement.yaml` can be edited from inside the container.
        yield Label(self._texts[1], classes="value", markup=False)


class Detail(VerticalScroll, can_focus=False):
    """What is known about the selected engagement and what can be done with it."""

    async def show(self, row: fake.Row | None) -> None:
        await self.remove_children()
        if row is None:
            self.border_title = ""
            return
        self.border_title = row.id
        style = STATE_STYLES[row.state].replace("$muted", "bold")
        state = Content.from_markup("[{}]{}[/]".format(style, row.state))
        parts = [
            Static(row.description, id="description", markup=False),
            Fact("State", state, "-wide-only"),
            Fact("Image", row.image),
            Fact("Modes", row.modes, "-wide-only"),
            Fact("Created", row.created),
            Fact("Changed", row.changed, "-wide-only"),
            Fact("Files", row.files, "-wide-only"),
            Vertical(
                Label("Workspace", classes="name"),
                Label("~/.local/share/hdock/workspaces/" + row.id, markup=False),
                id="workspace",
            ),
        ]
        actions = [KeyHint(*action, width=6) for action in ACTIONS[row.state]]
        if row.state in WARNINGS:
            parts.append(Static(WARNINGS[row.state], id="warning", classes="-wide-only"))
            actions.insert(0, Static("", classes="-wide-only"))
        await self.mount(Vertical(*parts, id="facts"), Vertical(*actions, id="actions"))


class NewScreen(ModalScreen[tuple[str, str, str] | None]):
    """Returns the ID, the description and the image, or None if it is cancelled."""

    BINDINGS = [Binding("escape", "dismiss(None)")]

    def compose(self) -> ComposeResult:
        with Container(id="new", classes="dialog") as dialog:
            dialog.border_title = "New engagement"
            with Horizontal(classes="row -tight"):
                yield Label("ID", classes="label")
                yield Input(id="id")
            yield Label("3 to 40: a-z, 0-9 and hyphens", id="rule", classes="help")
            with Horizontal(classes="row"):
                yield Label("Description", classes="label")
                yield Input(id="text")
            with Horizontal(classes="row"):
                yield Label("Image", classes="label")
                with RadioSet():
                    for position, image in enumerate(fake.IMAGES):
                        built = "[$muted]{}[/]".format(image.built)
                        if image.outdated:
                            built = "[$warning]{}, rebuild it[/]".format(image.built)
                        label = "{}{}".format(image.tag.ljust(27), built)
                        yield ImageButton(label, value=position == 0)
            with Horizontal(classes="row"):
                yield Label("Workspace", classes="label")
                yield Label("", id="path", markup=False)
            with Horizontal(classes="buttons"):
                yield Button("Create", id="create", classes="-primary", disabled=True)
                yield Button("Cancel", id="cancel")

    def on_mount(self) -> None:
        self._validate("")

    @on(Input.Changed, "#id")
    def _id_changed(self, event: Input.Changed) -> None:
        self._validate(event.value)

    def _validate(self, value: str) -> None:
        valid = ID_PATTERN.fullmatch(value) is not None
        self.query_one("#rule").set_class(bool(value) and not valid, "-invalid")
        self.query_one("#create", Button).disabled = not valid
        self.query_one("#path", Label).update("~/.local/share/hdock/workspaces/" + value)

    @on(Input.Submitted)
    @on(Button.Pressed, "#create")
    def _create(self) -> None:
        engagement_id = self.query_one("#id", Input).value
        if ID_PATTERN.fullmatch(engagement_id) is None:
            return
        image = fake.IMAGES[self.query_one(RadioSet).pressed_index]
        self.dismiss((engagement_id, self.query_one("#text", Input).value, image.tag))

    @on(Button.Pressed, "#cancel")
    def _cancel(self) -> None:
        self.dismiss(None)


class DeleteScreen(ModalScreen[str]):
    """Returns `delete`, `archive` or `keep`."""

    BINDINGS = [Binding("escape", "dismiss('keep')")]

    def __init__(self, row: fake.Row) -> None:
        super().__init__()
        self._row = row

    def compose(self) -> ComposeResult:
        row = self._row
        files, size = row.files.split(", ")
        with Container(id="delete", classes="dialog -danger") as dialog:
            dialog.border_title = "Delete " + row.id
            yield Label("[bold]This deletes all its files and cannot be undone.[/]", classes="row")
            with Vertical(classes="row"):
                for name, value in (
                    ("Created", row.created),
                    ("Last change", row.changed),
                    ("Contents", "{} files, {}".format(files, size)),
                    ("Directory", "~/.local/share/hdock/workspaces/" + row.id),
                ):
                    with Horizontal(classes="row -tight"):
                        yield Label(name, classes="label")
                        yield Label(value, markup=False)
            yield Label("Type {} to delete it".format(row.id), markup=False)
            yield Input(id="name")
            with Horizontal(classes="buttons"):
                yield Button("Delete", id="confirm", classes="-delete", disabled=True)
                if row.state != "running":
                    yield Button("Archive first", id="archive", classes="-secondary")
                yield Button("Keep it", id="keep")

    @on(Input.Changed)
    def _name_changed(self, event: Input.Changed) -> None:
        self.query_one("#confirm", Button).disabled = event.value != self._row.id

    @on(Input.Submitted)
    def _submitted(self, event: Input.Submitted) -> None:
        # The same as in the CLI: anything but the exact name, Enter included, keeps it.
        if event.value == self._row.id:
            self.dismiss("delete")
        else:
            self.dismiss("keep")

    @on(Button.Pressed)
    def _pressed(self, event: Button.Pressed) -> None:
        results = {"confirm": "delete", "archive": "archive", "keep": "keep"}
        self.dismiss(results[event.button.id])


class MainScreen(Screen):
    HORIZONTAL_BREAKPOINTS = [(0, "-narrow"), (110, "-wide")]
    VERTICAL_BREAKPOINTS = [(0, "-short"), (30, "-tall")]
    BINDINGS = [
        Binding("s", "start"),
        Binding("x", "stop"),
        Binding("a", "archive"),
        Binding("d", "delete"),
        Binding("n", "new"),
        Binding("b", "build"),
        Binding("l", "toggle_output"),
        Binding("i", "toggle_images"),
        Binding("q", "quit"),
    ]

    def __init__(self) -> None:
        super().__init__()
        self.build: Build | None = None
        self._shown_steps = ""

    def compose(self) -> ComposeResult:
        with Horizontal(id="top"):
            with Vertical(id="lists"):
                yield EngagementsTable(
                    "Engagements",
                    (("ID", 16), ("State", 16), ("Modes", 10), ("Created", 22)),
                    id="engagements",
                )
                yield ImagesTable(
                    "Images", (("Tag", 30), ("Modes", 10), ("Built", 16), ("Size", 8)), id="images"
                )
            yield Detail(id="detail", classes="panel")
        with Horizontal(id="build", classes="panel"):
            yield Static(id="summary")
            yield Horizontal(KeyHint("l", "Show output", "toggle_output"), id="toggle")
            with Vertical(id="steps"):
                yield Static(id="step-list")
                yield Static(BUILD_NOTE, id="note")
                yield KeyHint("l", "Hide output", "toggle_output")
            yield RichLog(id="output", wrap=False, max_lines=5000)
        with Horizontal(id="keys"):
            yield KeyHint("n", "New", "new")
            yield KeyHint("b", "Build", "build")
            yield KeyHint("/", "Filter", "filter")
            with Horizontal(classes="-wide-only"):
                yield KeyHint("Tab", "Next panel", "app.focus_next")
            with Horizontal(classes="-narrow-only"):
                yield KeyHint("i", "Images", "toggle_images")
            yield KeyHint("^p", "All commands", "app.command_palette")
            yield Static(id="space")
            yield KeyHint("q", "Quit", "quit")

    def on_mount(self) -> None:
        self._fill()
        self.set_interval(0.25, self._show_build)

    def _fill(self, selected: str = "lab-web") -> None:
        table = self.query_one("#engagements", Table)
        table.clear()
        for row in fake.ENGAGEMENTS:
            table.add_row(
                Text(row.id),
                self._styled(row.state, STATE_STYLES[row.state]),
                self._styled(row.modes, "$muted"),
                self._styled(row.created, "$muted"),
                key=row.id,
            )
        table.move_cursor(row=table.get_row_index(selected))
        images = self.query_one("#images", Table)
        images.clear()
        for image in fake.IMAGES:
            built = "$muted"
            if image.outdated:
                built = "$warning"
            images.add_row(
                Text(image.tag),
                self._styled(image.modes, "$muted"),
                self._styled(image.built, built),
                self._styled(image.size, "$muted"),
                key=image.tag,
            )

    def _styled(self, text: str, style: str) -> Text:
        """Cells take Rich text, which does not know the theme's variables."""
        for name, color in self.app.theme_variables.items():
            style = re.sub(r"\${}\b(?!-)".format(re.escape(name)), color, style)
        return Text(text, style=style)

    @property
    def selected(self) -> fake.Row:
        return fake.ENGAGEMENTS[self.query_one("#engagements", Table).cursor_row]

    @on(DataTable.RowHighlighted, "#engagements")
    async def _row_changed(self) -> None:
        await self.query_one(Detail).show(self.selected)

    def _allowed(self, action: str) -> bool:
        return any(action == allowed for _, _, allowed in ACTIONS[self.selected.state])

    def _change(self, action: str, state: str) -> None:
        if self._allowed(action):
            self.selected.state = state
            self._fill(self.selected.id)

    def action_shell(self) -> None:
        if self._allowed("shell"):
            self.notify("Here the TUI is suspended and the shell opens.")

    def action_start(self) -> None:
        self._change("start", "running")

    def action_stop(self) -> None:
        self._change("stop", "stopped")

    def action_archive(self) -> None:
        if self._allowed("archive"):
            self.notify("Archiving…")

    def action_filter(self) -> None:
        self.notify("Not drawn here. See tui.md.")

    @work
    async def action_delete(self) -> None:
        if self.selected.state != "no workspace":
            await self.app.push_screen_wait(DeleteScreen(self.selected))

    @work
    async def action_new(self) -> None:
        await self.app.push_screen_wait(NewScreen())

    def action_toggle_images(self) -> None:
        self.toggle_class("-images")

    def action_quit(self) -> None:
        if self.build is not None:
            self.build.cancelled = True
        self.app.exit()

    # Build ------------------------------------------------------------------

    def action_build(self) -> None:
        if self.build is not None and self.build.ended is None:
            self.add_class("-output")
            return
        self.build = Build()
        self.query_one(RichLog).clear()
        self.set_class(True, "-has-build")
        self.set_class(True, "-output")
        self._run_build(self.build, fake_build)

    @work(thread=True, exit_on_error=False)
    def _run_build(self, build: Build, run: Callable[[Build], str]) -> None:
        try:
            build.result = run(build)
        except BuildCancelledError:
            build.error = "Cancelled"
        finally:
            build.ended = time.monotonic()

    def action_toggle_output(self) -> None:
        if self.build is not None:
            self.toggle_class("-output")
            self._show_build()

    def _show_build(self) -> None:
        build = self.build
        if build is None:
            return
        output = self.query_one(RichLog)
        # A RichLog that is not displayed has no width yet, so the lines wait for it.
        while build.lines and output.size.width:
            output.write(Text(build.lines.popleft()))
        panel = self.query_one("#build")
        time_text = elapsed_text(build.elapsed)
        summary = self.query_one("#summary", Static)
        if build.ended is None:
            panel.border_title = "Building light, {}, step {} of {}".format(
                time_text, len(build.steps), len(fake.STEPS)
            )
            name = "Starting"
            if build.steps:
                name = build.steps[-1][0]
            summary.update("[bold $accent]Now[/] " + name)
        elif build.error:
            panel.border_title = "Last build"
            summary.update("[bold $error]Failed[/] after {}: {}".format(time_text, build.error))
        else:
            panel.border_title = "Last build"
            summary.update("[bold $success]Done[/] {} in {}".format(build.result, time_text))
        self.query_one("#note").display = build.ended is None
        self.query_one("#step-list", Static).update(self._steps_markup(build))

    def _steps_markup(self, build: Build) -> str:
        lines = []
        starts = [start for _, start in build.steps]
        for position, name in enumerate(fake.STEPS):
            if position >= len(starts):
                lines.append("[$dim]      {}[/]".format(name))
                continue
            end = build.ended
            if position + 1 < len(starts):
                end = starts[position + 1]
            if end is None:
                spent = elapsed_text(time.monotonic() - starts[position])
                text = "[bold $accent]now[/]   [bold]{}{}[/]"
            else:
                spent = elapsed_text(end - starts[position])
                text = "[bold $success]done[/]  {}{}"
            lines.append(text.format(name.ljust(36), spent))
        return "\n".join(lines)


def fake_build(build: Build) -> str:
    """Stands in for `images.build`, with its same two callbacks."""
    for step in fake.STEPS:
        build.on_step(step)
        for line in fake.OUTPUT:
            time.sleep(0.15)
            build.on_line(line)
    return "hdock:light-2026.12.24.2"


class ReferenceApp(App):
    CSS_PATH = "hdock.tcss"
    TITLE = "hdock"

    def get_theme_variable_defaults(self) -> dict[str, str]:
        """So that the styles also load with Textual's other themes."""
        return dict(THEME.variables)

    def on_mount(self) -> None:
        self.register_theme(THEME)
        self.theme = "hdock"
        self.push_screen(MainScreen())


if __name__ == "__main__":
    ReferenceApp().run()
