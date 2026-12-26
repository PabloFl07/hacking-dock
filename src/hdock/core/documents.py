"""The YAML files of a workspace: read without trusting them, and written in one go.

The container can write to them, so nothing in them is taken for granted.
"""

import errno
import os
import secrets
import stat
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

import yaml

from hdock.core.errors import HdockError

# Far more than anyone writes by hand: it only avoids filling the memory.
_MAX_SIZE = 1_000_000
_MAX_SHOWN = 60

# What to say of a text that is not `is_showable`.
NOT_SHOWABLE = "has control characters, which could change the terminal"


@dataclass(frozen=True)
class Problem:
    """Something wrong in a file. `field` is empty if it is the whole file."""

    file: str
    field: str
    text: str

    def __str__(self) -> str:
        if self.field:
            return "{} {}".format(self.field, self.text)
        return self.text


class Report:
    """Everything found while reading a file, instead of stopping at the first problem.

    The problems prevent starting the engagement. The warnings do not.
    """

    def __init__(self, file: str) -> None:
        self.file = file
        self.problems: list[Problem] = []
        self.warnings: list[Problem] = []

    def problem(self, field: str, text: str) -> None:
        """Only the first one of each field, which is the cause of the others."""
        for known in self.problems:
            if not known.field or field == known.field or field.startswith(known.field + "."):
                return
        self.problems.append(Problem(self.file, field, text))

    def warn(self, field: str, text: str) -> None:
        self.warnings.append(Problem(self.file, field, text))


class Table:
    """A mapping inside a file. What is missing or not valid is read as None and reported."""

    def __init__(self, content: dict[Any, Any], path: str, report: Report) -> None:
        self._content = content
        self._path = path
        self._report = report

    def path(self, key: str) -> str:
        if self._path:
            return self._path + "." + key
        return key

    def unknown(self, known: tuple[str, ...]) -> list[str]:
        """Full names of the keys that are not in `known`, ready to be shown."""
        return [self.path(_key_name(key)) for key in self._content if key not in known]

    def text(self, key: str, required: bool = False) -> str | None:
        value = self._value(key, required)
        if value is None:
            return None
        if not isinstance(value, str):
            self._report.problem(self.path(key), "must be text. Write it in quotes")
            return None
        if not is_showable(value):
            self._report.problem(self.path(key), NOT_SHOWABLE)
            return None
        return value

    def texts(self, key: str) -> tuple[str, ...]:
        found = []
        for position, value in enumerate(self.entries(key)):
            field = "{}[{}]".format(self.path(key), position)
            if not isinstance(value, str) or not value.strip():
                self._report.problem(field, "must be text. Write it in quotes")
            elif not is_showable(value):
                self._report.problem(field, NOT_SHOWABLE)
            else:
                found.append(value)
        return tuple(found)

    def moment(self, key: str, required: bool = False) -> datetime | None:
        """A date with its time and its zone. YAML reads it as text only if it is in quotes."""
        value = self._value(key, required)
        if isinstance(value, str):
            value = _from_iso(datetime, value)
            if value is None:
                self._report.problem(self.path(key), "is not a valid date with its time")
        if value is None:
            return None
        if not isinstance(value, datetime):
            self._report.problem(self.path(key), "is not a valid date with its time")
            return None
        if value.tzinfo is None:
            self._report.problem(self.path(key), "does not include the time zone")
            return None
        return value

    def day(self, key: str) -> date | None:
        """A date without a time."""
        value = self._value(key, False)
        if isinstance(value, str):
            value = _from_iso(date, value)
        elif value is None:
            return None
        # isinstance will not do: a datetime is also a date.
        if type(value) is not date:
            self._report.problem(self.path(key), "must be a date such as 2027-01-31")
            return None
        return value

    def entries(self, key: str) -> list[Any]:
        value = self._value(key, False)
        if value is None:
            return []
        if not isinstance(value, list):
            self._report.problem(self.path(key), "must be a list")
            return []
        return value

    def table(self, key: str, required: bool = False) -> "Table":
        """Empty if it is missing or is not a mapping."""
        return self.nested(self._value(key, required), self.path(key))

    def nested(self, value: Any, path: str) -> "Table":
        if value is None:
            value = {}
        if not isinstance(value, dict):
            self._report.problem(path, "must have fields inside")
            value = {}
        return Table(value, path, self._report)

    def _value(self, key: str, required: bool) -> Any:
        value = self._content.get(key)
        if value is None and required:
            self._report.problem(self.path(key), "is missing")
        return value


class _Loader(yaml.SafeLoader):
    """Rejects what could lose data, repeated keys, or multiply it, aliases."""

    def compose_node(self, parent: yaml.Node | None, index: Any) -> yaml.Node | None:
        if self.check_event(yaml.AliasEvent):
            mark = self.peek_event().start_mark
            raise yaml.composer.ComposerError(None, None, "aliases are not accepted", mark)
        return super().compose_node(parent, index)

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        seen = set()
        for key, _ in node.value:
            if not isinstance(key, yaml.ScalarNode):
                continue
            if key.value in seen:
                raise yaml.constructor.ConstructorError(
                    None, None, "{} is repeated".format(shown(key.value)), key.start_mark
                )
            seen.add(key.value)
        return super().construct_mapping(node, deep)


def load(file: Path, version: int, report: Report) -> Table | None:
    """The contents of the file. None if they cannot be used, which is left in the report."""
    try:
        content = read(file)
    except HdockError as error:
        report.problem("", str(error))
        return None
    return versioned(content, version, report)


def versioned(content: dict[Any, Any], version: int, report: Report) -> Table | None:
    """What was read, ready to be checked. None if it is of another version."""
    table = Table(content, "", report)
    found = content.get("schema_version")
    # isinstance will not do: True is also an int.
    if type(found) is not int or found != version:
        # Without knowing the version, the other fields mean nothing.
        report.problem("schema_version", "must be {}".format(version))
        return None
    return table


def read(file: Path) -> dict[Any, Any]:
    """Raises `HdockError` if it is not a regular file with a YAML mapping."""
    return parse(read_bytes(file))


def read_bytes(file: Path) -> bytes:
    """Raises `HdockError` if it is not a regular file."""
    try:
        return _read_regular(file)
    except FileNotFoundError as error:
        raise HdockError("it is missing") from error
    except OSError as error:
        if error.errno == errno.ELOOP:
            raise HdockError("it is a link, not a regular file") from error
        raise HdockError("it cannot be read: {}".format(error.strerror)) from error


def parse(content: bytes) -> dict[Any, Any]:
    """Raises `HdockError` if it is not a YAML mapping."""
    loader = None
    try:
        # It decodes the start of the file on being created.
        loader = _Loader(content)
        found = loader.get_single_data()
    # ValueError: a date such as 2026-13-40.
    except (yaml.YAMLError, ValueError) as error:
        raise HdockError("it is not valid YAML: {}".format(error)) from error
    # PyYAML fails in any way when a value does not fit its tag, as in `!!bool x`, or with
    # thousands of nested lists. None of them can prevent reading the other engagements.
    except Exception as error:
        raise HdockError(
            "it is not valid YAML: a value does not fit its type, or there are too many levels"
        ) from error
    finally:
        if loader is not None:
            loader.dispose()
    if not isinstance(found, dict):
        raise HdockError("it has no fields")
    return found


def write(file: Path, content: dict[Any, Any]) -> None:
    """Replaces the file in one go: if it fails, the previous one is left as it was."""
    text = yaml.safe_dump(content, allow_unicode=True, sort_keys=False)
    write_bytes(file, text.encode("utf-8"))


def write_bytes(file: Path, content: bytes) -> None:
    """The same, with contents that are already written."""
    temporary = file.with_name(".{}.{}".format(file.name, secrets.token_hex(4)))
    try:
        # "x" does not follow links.
        with temporary.open("xb") as target:
            target.write(content)
        temporary.replace(file)
    except OSError as error:
        raise HdockError("Cannot write {}: {}".format(file, error.strerror)) from error
    finally:
        temporary.unlink(missing_ok=True)


def is_showable(text: str) -> bool:
    """Whether it can be written to the terminal as it is. Line breaks and tabs are fine."""
    for character in text:
        # Cs: half a character, which cannot be written anywhere.
        if unicodedata.category(character) in ("Cc", "Cs") and character not in "\n\t":
            return False
    return True


def shown(value: str) -> str:
    """A text of the file to put in a message: short, and without control characters."""
    if len(value) > _MAX_SHOWN:
        value = value[:_MAX_SHOWN] + "…"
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


def _read_regular(file: Path) -> bytes:
    # Checked once open: the container could change the file in between. Opening a pipe would
    # block without O_NONBLOCK.
    descriptor = os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(descriptor, "rb") as source:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise HdockError("it is not a regular file")
        content = source.read(_MAX_SIZE + 1)
    if len(content) > _MAX_SIZE:
        raise HdockError("it is too large")
    return content


def _key_name(key: Any) -> str:
    if isinstance(key, str) and key.isprintable() and 0 < len(key) <= _MAX_SHOWN:
        return key
    return shown(str(key))


def _from_iso(kind: type, value: str) -> Any:
    try:
        return kind.fromisoformat(value)
    except ValueError:
        return None
