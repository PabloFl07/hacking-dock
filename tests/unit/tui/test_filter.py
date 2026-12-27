"""The filter of the engagements."""

from dataclasses import replace

import pytest
from driver import NARROW, WIDE, use
from fake_core import engagement
from textual.widgets import DataTable

from hdock.core.inventory import State


def listed(terminal):
    """IDs in the list, as shown."""
    return [
        row.key.value for row in terminal.main.query_one("#engagements", DataTable).ordered_rows
    ]


@pytest.mark.parametrize(
    ("typed", "found"),
    [
        ("WEB", ["lab-web"]),
        ("accion", ["old-lab"]),
        ("ACCIÓN", ["old-lab"]),
        ("lab", ["lab-demo", "lab-web", "old-lab"]),
        ("lbw", []),
        ("[", ["lab-demo"]),
        ("Running", ["lab-demo"]),
        ("no cont", ["old-lab"]),
        ("wifi", ["lab-web"]),
    ],
)
def test_filter_looks_in_the_texts_of_the_engagement(core, typed, found):
    """The list keeps the engagements that contain the text, ignoring case and accents.

    Case: a description with an accent cannot be found without typing it, or a state is not found.
    Affects: tui.tables.EngagementsPanel
    How: three engagements with different descriptions, states and modes; one
        description looks like markup.
    """
    core.statuses = [
        engagement("lab-demo", State.RUNNING, "Tests [red]"),
        replace(engagement("lab-web", description=""), modes=("ad", "wifi")),
        engagement("old-lab", State.NO_CONTAINER, "Acción"),
    ]

    async def scenario(terminal):
        await terminal.press("slash")
        await terminal.type(typed)
        assert listed(terminal) == found
        assert "─ Engagements, {} of 3 ─".format(len(found)) in terminal.text
        assert ("No engagements match the filter." in terminal.text) == (not found)
        if not found:
            assert "Enter  " not in terminal.text

    use(scenario)


def test_letters_in_the_filter_are_not_actions(core):
    """What is typed in the filter is only text.

    Case: a filter with an `x` stops a container, or one with a `q` closes the TUI.
    Affects: tui.main_screen, tui.tables.EngagementsPanel
    How: the keys of all the actions, one by one.
    """

    async def scenario(terminal):
        await terminal.press("slash", *"sxadnbclijkqP")
        assert terminal.main.query_one("#filter").value == "sxadnbclijkqP"
        assert terminal.app.screen is terminal.main

    use(scenario)
    assert core.calls == []


def test_filter_stays_until_it_is_removed(core):
    """Enter goes back to the list with the filter on, and Esc removes it from both places.

    Case: the filter cannot be removed, or a refresh loses it or changes the selection.
    Affects: tui.tables.EngagementsPanel
    How: Enter, a refresh with a new engagement before the others, and Esc in the list; then Esc
        in the field, and Enter with the field empty.
    """
    core.statuses = [engagement(name, description="") for name in ("lab-web", "net", "web-two")]

    async def scenario(terminal):
        field = terminal.main.query_one("#filter")
        await terminal.press("slash", *"web", "enter", "j")
        assert terminal.app.focused.id == "engagements"
        assert terminal.selected == "web-two"
        core.statuses.insert(0, engagement("a-web"))
        await terminal.refresh()
        assert listed(terminal) == ["a-web", "lab-web", "web-two"]
        assert terminal.selected == "web-two"
        await terminal.press("escape")
        assert len(listed(terminal)) == 4
        assert terminal.selected == "web-two"
        assert not field.display
        assert "─ Engagements ─" in terminal.text

        await terminal.press("slash", *"net", "escape")
        assert len(listed(terminal)) == 4
        assert terminal.app.focused.id == "engagements"
        await terminal.press("slash", "enter")
        assert not field.display
        assert terminal.app.focused.id == "engagements"

    use(scenario)


@pytest.mark.parametrize(("typed", "kept"), [("demo", False), ("lab", True)])
def test_new_engagement_is_not_hidden_by_the_filter(core, typed, kept):
    """The filter is removed only if it would hide the engagement just created.

    Case: the new engagement is not seen, and Enter opens the shell of another one.
    Affects: tui.tables.EngagementsPanel, tui.main_screen
    How: a creation with a filter that leaves the new one out, and with one that does not.
    """

    async def scenario(terminal):
        await terminal.press("slash", *typed, "enter", "n", *"new-lab", "enter")
        assert terminal.selected == "new-lab"
        assert ("Engagements, " in terminal.text) == kept
        assert terminal.main.query_one("#filter").display == kept

    use(scenario)


@pytest.mark.parametrize("size", [WIDE, (153, 34), NARROW])
def test_filter_and_palette_fit_the_terminal(core, size):
    """In every size the filter is at the end of its panel, and the palette is whole.

    Case: at 80x24 the filter opens under the images, or the last commands are cut.
    Affects: tui.tables, tui.palette, hdock.tcss
    How: `/` with the images in sight if they hide the list, and then the palette.
    """

    async def scenario(terminal):
        assert "/ Filter" in terminal.text
        assert "Shift+P All commands" in terminal.text
        await terminal.press("i", "slash")
        lines = terminal.text.splitlines()
        [position] = [n for n, line in enumerate(lines) if "Filter by ID" in line]
        assert lines[position + 1].startswith("╰")
        assert "lab-web" in terminal.text
        await terminal.press("escape", "P")
        await terminal.shows("│ Quit ")
        assert "│ lab-demo: Open a shell " in terminal.text
        assert terminal.text.splitlines()[-1].rstrip().endswith("q Quit")

    use(scenario, size)
