"""`scope.yaml`: what may be tested, what may not, and when.

Checking it never generates traffic: domains are not resolved.
"""

import ipaddress
import re
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from hdock.core import documents, paths, urls
from hdock.core.documents import Report, Table
from hdock.core.errors import HdockError
from hdock.core.safe_text import shown

FILE_NAME = "scope.yaml"
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

_SCHEMA_VERSION = 1
_KEYS = ("schema_version", "targets", "excluded", "window", "restrictions")
_TARGET_KEYS = ("type", "value", "mac", "note")
_WINDOW_KEYS = ("days", "hours", "timezone")

_MAC = re.compile(r"[0-9a-f]{2}(:[0-9a-f]{2}){5}|[0-9a-f]{2}(-[0-9a-f]{2}){5}", re.IGNORECASE)
_LABEL = re.compile(r"[a-z0-9_]([a-z0-9_-]*[a-z0-9_])?")
# The last hour of the day can be written as 24:00.
_HOURS = re.compile(r"([01]\d|2[0-3]):[0-5]\d-(([01]\d|2[0-3]):[0-5]\d|24:00)")
_ANY_SUBDOMAIN = "*."

type _Network = ipaddress.IPv4Network | ipaddress.IPv6Network


class TargetType(StrEnum):
    IP = "ip"
    CIDR = "cidr"
    DOMAIN = "domain"
    SSID = "ssid"
    APP = "app"


@dataclass(frozen=True)
class Target:
    """`value` is as it was written."""

    type: TargetType
    value: str
    mac: str | None = None
    note: str | None = None


@dataclass(frozen=True)
class Window:
    """`hours` is like `09:00-14:00`. If it goes past midnight, it belongs to the first day."""

    days: tuple[str, ...]
    hours: str | None
    timezone: str | None


@dataclass(frozen=True)
class Scope:
    targets: tuple[Target, ...]
    excluded: tuple[Target, ...]
    window: Window
    restrictions: tuple[str, ...]


@dataclass(frozen=True)
class Checked:
    """`content` is None if it could not be read, and `scope` if there is any mistake in it.

    What an audit still needs is a problem too, but not a mistake: then there is a scope.
    """

    content: bytes | None
    scope: Scope | None
    report: Report

    @property
    def has_mistakes(self) -> bool:
        return self.scope is None


def load(directory: Path, audit: bool) -> Checked:
    """Reads and checks the scope.

    An audit needs targets and a whole window. In a lab, everything can be empty.
    """
    try:
        content = documents.read_bytes(directory / FILE_NAME)
    except HdockError as error:
        report = Report(FILE_NAME)
        report.problem("", str(error))
        return Checked(None, None, report)
    return check(content, audit)


def check(content: bytes, audit: bool) -> Checked:
    """The same, with contents that are already read."""
    report = Report(FILE_NAME)
    try:
        fields = documents.parse(content)
    except HdockError as error:
        report.problem("", str(error))
        return Checked(content, None, report)
    found = _scope(fields, False, report)
    if audit:
        # Everything again: what is missing goes along with the mistakes, in the order of the file.
        report = Report(FILE_NAME)
        _scope(fields, True, report)
    return Checked(content, found, report)


def read_prepared(file: Path) -> bytes:
    """A scope written by the user somewhere else, to be copied as it is.

    Something may be missing, but nothing can be wrong: it raises `HdockError` with everything.
    """
    try:
        content = documents.read_bytes(paths.user_file(file))
    except HdockError as error:
        raise HdockError("Cannot use {}: {}".format(file, error)) from error
    report = check(content, audit=False).report
    if report.problems:
        raise HdockError("Cannot use {} until this is fixed:\n{}".format(file, report.listing))
    return content


def is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def is_mac(value: str) -> bool:
    return _MAC.fullmatch(value) is not None


def _scope(fields: dict[Any, Any], audit: bool, report: Report) -> Scope | None:
    """None if there is any problem."""
    table = documents.versioned(fields, _SCHEMA_VERSION, report)
    if table is None:
        return None
    _reject_unknown(table, _KEYS, report)
    targets = _targets(table, "targets", report)
    excluded = _targets(table, "excluded", report)
    _check_exclusions(targets, excluded, report)
    window = _window(table.table("window"), audit, report)
    restrictions = table.texts("restrictions")
    if not table.entries("targets"):
        if audit:
            report.problem("targets", "must have at least one target in an audit")
        else:
            report.warn("targets", "is empty: nothing says what may be tested")
    if report.problems:
        return None
    return Scope(tuple(targets.values()), tuple(excluded.values()), window, restrictions)


def _reject_unknown(table: Table, known: tuple[str, ...], report: Report) -> None:
    """Not a warning: with a typo in `excluded`, nothing would be excluded."""
    for field in table.unknown(known):
        report.problem(field, "is unknown. The accepted ones are: {}".format(", ".join(known)))


def _targets(table: Table, key: str, report: Report) -> dict[str, Target]:
    """The valid ones, each with the name of its field."""
    found = {}
    for position, entry in enumerate(table.entries(key)):
        field = "{}[{}]".format(key, position)
        if not entry:
            report.problem(field, "is empty")
            continue
        target = _target(table.nested(entry, field), report)
        if target is not None:
            found[field] = target
    return found


def _target(entry: Table, report: Report) -> Target | None:
    _reject_unknown(entry, _TARGET_KEYS, report)
    name = entry.text("type", required=True)
    value = entry.text("value", required=True)
    mac = entry.text("mac")
    note = entry.text("note")
    if mac is not None and not is_mac(mac):
        report.problem(entry.path("mac"), "is not a MAC address: {}".format(shown(mac)))
    if name is None or value is None:
        return None
    if name not in list(TargetType):
        report.problem(
            entry.path("type"),
            "must be one of: {}. It is {}".format(", ".join(TargetType), shown(name)),
        )
        return None
    kind = TargetType(name)
    reason = _why_invalid(kind, value)
    if reason is not None:
        report.problem(entry.path("value"), "{}: {}".format(reason, shown(value)))
        return None
    return Target(kind, value, mac, note)


def _why_invalid(kind: TargetType, value: str) -> str | None:
    """None if the value has the format of its type."""
    if not value.strip():
        return "is empty"
    if kind == TargetType.IP and not is_ip(value):
        return "is not an IP address. For a range, the type is cidr"
    if kind == TargetType.CIDR:
        return _why_invalid_range(value)
    if kind == TargetType.DOMAIN and _domain(value) is None:
        return "is not a domain name. For a URL, the type is app"
    if kind == TargetType.APP:
        return _why_invalid_app(value)
    return None


def _why_invalid_app(value: str) -> str | None:
    """Any text will do, unless it is an address that would not be compared with the others."""
    if urls.is_url(value):
        url = urls.parse(value)
        if url is None or _host(url) is None:
            return "is not a URL such as https://www.example.com/panel"
        return None
    if _is_address(value.strip()):
        return "is an address. Its type is ip, or cidr for a range"
    found = urls.split_address(value)
    if found is None:
        return None
    host, has_port, has_path = found
    # A name without a dot and with a path may be two names, such as CRM/ERP.
    is_whole = is_ip(host) or "." in host
    is_host = is_ip(host) or _domain(host) is not None
    if is_host and (has_port or (has_path and is_whole)):
        return "has no scheme. Write it whole, such as https://www.example.com/panel"
    return None


def _is_address(value: str) -> bool:
    try:
        ipaddress.ip_network(value, strict=False)
    except ValueError:
        return is_ip(value)
    return True


def _host(url: urls.Url) -> Target | None:
    """What the URL points to, as a target. None if it is neither an address nor a domain.

    `*.` is not accepted: that URL and another one could share only a part.
    """
    if is_ip(url.host):
        return Target(TargetType.IP, url.host)
    name = _domain(url.host)
    if name is None or name.startswith(_ANY_SUBDOMAIN):
        return None
    return Target(TargetType.DOMAIN, url.host)


def _why_invalid_range(value: str) -> str | None:
    try:
        network = ipaddress.ip_network(value, strict=False)
    except ValueError:
        network = None
    if network is None or "/" not in value or "%" in value:
        return "is not a range such as 192.0.2.0/24"
    try:
        ipaddress.ip_network(value)
    except ValueError:
        return "is not the start of its range, which is {}".format(network)
    return None


def _domain(value: str) -> str | None:
    """The name to compare, in lowercase and ASCII. None if it is not a domain."""
    prefix = ""
    name = value.removesuffix(".")
    if name.startswith(_ANY_SUBDOMAIN):
        prefix = _ANY_SUBDOMAIN
        name = name.removeprefix(_ANY_SUBDOMAIN)
    try:
        name = name.encode("idna").decode("ascii").lower()
    except UnicodeError:
        return None
    labels = name.split(".")
    if len(name) > 253 or not all(_LABEL.fullmatch(label) for label in labels):
        return None
    # An IP address, or a piece of one.
    if labels[-1].isdigit():
        return None
    return prefix + name


def _check_exclusions(
    targets: dict[str, Target], excluded: dict[str, Target], report: Report
) -> None:
    for field, target in targets.items():
        for exclusion in excluded.values():
            if _contains(exclusion, target):
                report.problem(
                    field,
                    "{} is excluded by {}".format(shown(target.value), shown(exclusion.value)),
                )
            elif _contains(target, exclusion):
                report.warn(
                    field,
                    "{} is authorized except for {}".format(
                        shown(target.value), shown(exclusion.value)
                    ),
                )


def _contains(outer: Target, inner: Target) -> bool:
    """Whether everything in `inner` is also in `outer`.

    Two ranges cannot overlap in any other way: one is always inside the other. Neither can two
    URLs.
    """
    if outer.type == TargetType.APP:
        return inner.type == TargetType.APP and _app_contains(outer, inner)
    if inner.type == TargetType.APP:
        url = urls.parse(inner.value)
        if url is None:
            return False
        inner = _host(url)
    outer_network = _network(outer)
    inner_network = _network(inner)
    if outer_network is not None and inner_network is not None:
        same_version = outer_network.version == inner_network.version
        return same_version and inner_network.subnet_of(outer_network)
    if outer.type != inner.type:
        return False
    if outer.type != TargetType.DOMAIN:
        return outer.value == inner.value
    return _domain_contains(_domain(outer.value), _domain(inner.value))


def _domain_contains(outer_name: str, inner_name: str) -> bool:
    if outer_name == inner_name:
        return True
    parent = outer_name.removeprefix(_ANY_SUBDOMAIN)
    if parent == outer_name:
        return False
    return inner_name.removeprefix(_ANY_SUBDOMAIN).endswith("." + parent)


def _app_contains(outer: Target, inner: Target) -> bool:
    outer_url = urls.parse(outer.value)
    inner_url = urls.parse(inner.value)
    if outer_url is None or inner_url is None:
        return outer.value == inner.value
    return outer_url.covers(inner_url) and _contains(_host(outer_url), _host(inner_url))


def _network(target: Target) -> _Network | None:
    if target.type not in (TargetType.IP, TargetType.CIDR):
        return None
    # Without its zone, such as `%eth0`, which a range does not accept.
    return ipaddress.ip_network(target.value.partition("%")[0])


def _window(table: Table, audit: bool, report: Report) -> Window:
    _reject_unknown(table, _WINDOW_KEYS, report)
    days = table.texts("days")
    hours = table.text("hours")
    timezone = table.text("timezone")
    for day in days:
        if day not in DAYS:
            report.problem(
                table.path("days"),
                "must be among: {}. It has {}".format(", ".join(DAYS), shown(day)),
            )
    if hours is not None:
        start, _, end = hours.partition("-")
        if _HOURS.fullmatch(hours) is None or start == end:
            report.problem(
                table.path("hours"), "must be like 09:00-14:00. It is {}".format(shown(hours))
            )
    if timezone is not None and not _is_timezone(timezone):
        report.problem(
            table.path("timezone"),
            "must be a time zone such as Europe/Madrid. It is {}".format(shown(timezone)),
        )
    if audit:
        for key, value in (("days", days), ("hours", hours), ("timezone", timezone)):
            if not value:
                report.problem(table.path(key), "is required in an audit")
    return Window(days, hours, timezone)


def _is_timezone(name: str) -> bool:
    try:
        ZoneInfo(name)
    # OSError: a directory such as `Europe`.
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return False
    return True
