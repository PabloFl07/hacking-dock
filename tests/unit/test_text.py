from pathlib import Path

import pytest

from hdock.core.documents import Problem
from hdock.core.readiness import Validation
from hdock.core.scope import Scope, Target, TargetType, Window
from hdock.text import not_ready_text, scope_lines


@pytest.mark.parametrize(
    ("count", "has_mistakes", "expected"),
    [
        (0, False, None),
        (1, False, "1 thing missing"),
        (4, False, "4 things missing"),
        (2, True, "2 things to fix"),
    ],
)
def test_what_is_left_to_do_is_counted(count, has_mistakes, expected):
    """It says how many things are missing, or that there is something to fix.

    Case: a typo in the scope is told as something missing, and the user looks for what to add.
    Affects: text.not_ready_text
    How: nothing, one and several problems, and some of them mistakes.
    """
    problems = (Problem("scope.yaml", "targets", "is wrong"),) * count
    validation = Validation(Path("/w"), None, None, None, problems, (), has_mistakes)
    assert not_ready_text(validation) == expected


def test_scope_is_shown_whole():
    """Everything in the scope is shown, and what is empty says so.

    Case: an exclusion or a restriction is left out, and the user tests what they must not.
    Affects: text.scope_lines
    How: a scope with a MAC, notes and only part of the window; then an empty one.
    """
    targets = (
        Target(TargetType.IP, "192.0.2.10", "00:00:5e:00:53:01", "Server"),
        Target(TargetType.DOMAIN, "example.com"),
    )
    excluded = (Target(TargetType.CIDR, "198.51.100.0/24", note="Residents"),)
    window = Window(("mon", "tue"), "09:00-14:00", None)
    assert scope_lines(Scope(targets, excluded, window, ("No denial of service",))) == [
        "Targets:",
        "  ip      192.0.2.10   00:00:5e:00:53:01  Server",
        "  domain  example.com",
        "Excluded:",
        "  cidr    198.51.100.0/24  Residents",
        "Window:",
        "  mon, tue  09:00-14:00",
        "Restrictions:",
        "  No denial of service",
    ]
    empty = scope_lines(Scope((), (), Window((), None, None), ()))
    assert empty.count("  -") == 4


def test_scope_cannot_send_codes_to_the_terminal():
    """Control characters in any text of the scope are shown, not obeyed.

    Case: the container hides an exclusion with an escape sequence in a note.
    Affects: text.scope_lines
    How: an escape in a value, a note and a restriction.
    """
    target = Target(TargetType.APP, "a\x1b[2J", note="b\x1b[2J")
    lines = scope_lines(Scope((target,), (), Window((), None, None), ("c\x1b[2J\nd",)))
    text = "\n".join(lines)
    assert "\x1b" not in text
    assert "  c\\x1b[2J\\nd" in lines
