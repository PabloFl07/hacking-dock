"""The details of an engagement as the texts of a form: what it shows, and what is typed in it."""

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date
from typing import Any

from hdock.core import metadata, metadata_changes, typed_paths
from hdock.core.errors import HdockError, UsageError
from hdock.core.metadata import Authorization, Engagement
from hdock.core.metadata_changes import Current
from hdock.core.safe_text import printable, shown
from hdock.core.scope import is_ip, is_mac

_SEPARATOR = re.compile(r"[,;\s]+")


@dataclass(frozen=True)
class Form:
    """One text for each field, in a single line. Empty if there is nothing.

    `document` is the path of another document: the one there is has no path, only a name.
    """

    description: str = ""
    client: str = ""
    start: str = ""
    expected_end: str = ""
    document: str = ""
    signer: str = ""
    emergency_contact: str = ""
    source_ips: str = ""
    source_macs: str = ""


@dataclass(frozen=True)
class Saved:
    changed: bool
    warning: str | None = None


class FormError(HdockError):
    """What is wrong in each field, by its name in `Form`. Nothing was saved."""

    def __init__(self, problems: dict[str, str]) -> None:
        super().__init__("\n".join(problems.values()))
        self.problems = problems


def of(engagement: Engagement) -> Form:
    """What the form shows at first."""
    authorization = engagement.authorization
    return Form(
        description=_line(engagement.description),
        client=_line(engagement.client),
        start=_line(engagement.start),
        expected_end=_line(engagement.expected_end),
        signer=_line(authorization.signer),
        emergency_contact=_line(authorization.emergency_contact),
        source_ips=", ".join(engagement.source_ips),
        source_macs=", ".join(engagement.source_macs),
    )


def save(current: Current, form: Form) -> Saved:
    """Changes and records what is different from the file. Something may be missing.

    Raises `FormError` with everything that is wrong. The comments of the file are lost.
    """
    engagement = current.engagement
    changed = _filled(engagement, form)
    if changed == engagement:
        return Saved(changed=False)
    warning = metadata_changes.save(current, metadata.rewritten(current.content, changed))
    return Saved(changed=True, warning=warning)


def _filled(engagement: Engagement, form: Form) -> Engagement:
    """The engagement with what is typed. What was not touched stays exactly as it is."""
    shown_before = of(engagement)
    problems = {}

    def read[Value](
        name: str, current: Value, empty: Value, parse: Callable[[str], Value]
    ) -> Value:
        text = getattr(form, name)
        if text == getattr(shown_before, name):
            return current
        text = text.strip()
        if not text:
            return empty
        try:
            return parse(text)
        except HdockError as error:
            problems[name] = str(error)
            return current

    authorization = engagement.authorization
    description = read("description", engagement.description, "", metadata.parse_text)
    client = read("client", engagement.client, None, metadata.parse_text)
    start = read("start", engagement.start, None, metadata.parse_day)
    expected_end = read("expected_end", engagement.expected_end, None, metadata.parse_day)
    document = read("document", authorization, authorization, _identify)
    signer = read("signer", authorization.signer, None, metadata.parse_text)
    contact = read("emergency_contact", authorization.emergency_contact, None, metadata.parse_text)
    source_ips = read("source_ips", engagement.source_ips, (), _parse_ips)
    source_macs = read("source_macs", engagement.source_macs, (), _parse_macs)
    both = start is not None and expected_end is not None
    if both and expected_end < start and not {"start", "expected_end"} & set(problems):
        problems["expected_end"] = "{} is before {}".format(expected_end, start)
    if problems:
        raise FormError(problems)
    return replace(
        engagement,
        description=description,
        client=client,
        start=start,
        expected_end=expected_end,
        authorization=replace(document, signer=signer, emergency_contact=contact),
        source_ips=source_ips,
        source_macs=source_macs,
    )


def _identify(text: str) -> Authorization:
    return metadata.identify_document(typed_paths.parse(text))


def _parse_ips(text: str) -> tuple[str, ...]:
    return _parse_list(text, is_ip, "an IP address")


def _parse_macs(text: str) -> tuple[str, ...]:
    return _parse_list(text, is_mac, "a MAC address")


def _parse_list(text: str, is_valid: Callable[[str], bool], kind: str) -> tuple[str, ...]:
    """Separated by commas or spaces."""
    found = tuple(value for value in _SEPARATOR.split(text) if value)
    for value in found:
        if not is_valid(value):
            raise UsageError("{} is not {}".format(shown(value), kind))
    return found


def _line(value: Any) -> str:
    """In a single line. Line breaks and tabs become spaces."""
    if value is None:
        return ""
    if isinstance(value, date):
        return value.isoformat()
    return printable(re.sub(r"\s", " ", value))
