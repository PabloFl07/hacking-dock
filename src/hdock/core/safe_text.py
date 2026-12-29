"""Texts that the container can write, made safe to show in a terminal."""

import unicodedata

# Of a text of the file inside a message.
MAX_SHOWN = 60
# What to say of a text that is not `is_showable`.
NOT_SHOWABLE = "has control characters, which could change the terminal"


def is_showable(text: str) -> bool:
    """Whether it can be written to the terminal as it is. Line breaks and tabs are fine."""
    for character in text:
        # Cs: half a character, which cannot be written anywhere.
        if unicodedata.category(character) in ("Cc", "Cs") and character not in "\n\t":
            return False
    return True


def shown(value: str, longest: int = MAX_SHOWN) -> str:
    """A text of the file to put in a message: short, and without control characters."""
    if len(value) > longest:
        value = value[:longest] + "…"
    return repr(value)


def printable(line: str) -> str:
    """A whole line of the file, with its control characters visible instead of working."""
    pieces = []
    for character in line:
        if character.isprintable():
            pieces.append(character)
        else:
            pieces.append(repr(character)[1:-1])
    return "".join(pieces)
