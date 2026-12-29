"""Editing an answer while it is typed: the arrows, and Tab to complete it."""

import sys
from collections.abc import Callable

# Returns the ways in which a text can go on, whole.
type Completer = Callable[[str], list[str]]


def is_usable() -> bool:
    """Whether everything goes to the terminal. Otherwise, the question would get in the output."""
    return sys.stdin.isatty() and sys.stdout.isatty() and sys.stderr.isatty()


def ask(question: str, completer: Completer | None) -> str:
    """Raises `EOFError` if there is nothing else to read."""
    try:
        # Loading it is what makes `input` accept the arrows. Some systems do not have it.
        import readline
    except ImportError:
        return input(question)

    # The answers are not offered again: one of them may be the name of what is deleted.
    readline.set_auto_history(False)
    if completer is None:
        return input(question)
    readline.set_completer(_by_position(completer))
    # The spaces are part of the path.
    readline.set_completer_delims("")
    _bind_tab(readline.parse_and_bind, "libedit" in (readline.__doc__ or ""), complete=True)
    try:
        return input(question)
    finally:
        readline.set_completer(None)
        _bind_tab(readline.parse_and_bind, "libedit" in (readline.__doc__ or ""), complete=False)


def _by_position(completer: Completer) -> Callable[[str, int], str | None]:
    """readline asks for them one by one, until there are no more."""
    found: list[str] = []

    def complete(text: str, position: int) -> str | None:
        if position == 0:
            found[:] = completer(text)
        if position < len(found):
            return found[position]
        return None

    return complete


def _bind_tab(bind: Callable[[str], None], is_libedit: bool, complete: bool) -> None:
    """The two libraries that Python can use have their own names for the same thing."""
    names = {
        (True, True): "bind ^I rl_complete",
        (True, False): "bind ^I ed-insert",
        (False, True): "tab: complete",
        (False, False): "tab: self-insert",
    }
    bind(names[(is_libedit, complete)])
