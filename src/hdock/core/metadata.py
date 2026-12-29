"""`engagement.yaml`: what an engagement is, who authorizes it and with which image it is done."""

import hashlib
import re
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from hdock.core import documents, paths
from hdock.core.documents import Report, Table
from hdock.core.errors import HdockError, UsageError
from hdock.core.safe_text import NOT_SHOWABLE, is_showable, shown
from hdock.core.scope import is_ip, is_mac

FILE_NAME = "engagement.yaml"

_SCHEMA_VERSION = 2
_KEYS = (
    "schema_version",
    "id",
    "type",
    "client",
    "description",
    "dates",
    "authorization",
    "source",
    "image",
    "status",
)
_TABLES = {
    "dates": ("created", "start", "expected_end", "closed"),
    "authorization": ("document", "sha256", "signer", "emergency_contact"),
    "source": ("ips", "macs"),
    "image": ("tag", "id", "base_digest", "modes", "built_at"),
}
_SHA256 = re.compile(r"[0-9a-f]{64}", re.IGNORECASE)


class Kind(StrEnum):
    LAB = "lab"
    AUDIT = "audit"


class Status(StrEnum):
    """Whether work goes on. It has nothing to do with the container."""

    OPEN = "open"
    CLOSED = "closed"


@dataclass(frozen=True)
class Authorization:
    """`document` is only its name: the document is not in the workspace."""

    document: str | None = None
    sha256: str | None = None
    signer: str | None = None
    emergency_contact: str | None = None


@dataclass(frozen=True)
class AuditDetails:
    """What an audit has and a lab does not. Whatever is not known yet is None."""

    client: str | None = None
    start: date | None = None
    expected_end: date | None = None
    authorization: Authorization = Authorization()


@dataclass(frozen=True)
class Engagement:
    """`source_ips` and `source_macs` are what the client was told the tests come from."""

    id: str
    description: str
    created_at: datetime
    image_tag: str
    image_id: str
    modes: tuple[str, ...]
    base_digest: str
    image_built_at: datetime
    kind: Kind = Kind.LAB
    status: Status = Status.OPEN
    client: str | None = None
    start: date | None = None
    expected_end: date | None = None
    closed_at: datetime | None = None
    authorization: Authorization = Authorization()
    source_ips: tuple[str, ...] = ()
    source_macs: tuple[str, ...] = ()


@dataclass(frozen=True)
class Loaded:
    """`engagement` is None if the file is damaged, and `content` if it could not be read.

    `readable` is there even if something is damaged, which is None in it. It is None only if
    nothing could be understood.

    What an audit still needs is a problem, but not a mistake.
    """

    content: bytes | None
    engagement: Engagement | None
    readable: Engagement | None
    # Known even if something else is damaged.
    kind: Kind
    report: Report
    has_mistakes: bool


def load(directory: Path, engagement_id: str | None = None) -> Loaded:
    """Reads and checks the file. Every problem is in the report.

    `engagement_id` is for a copy: normally it is the name of the directory.
    """
    try:
        content = documents.read_bytes(directory / FILE_NAME)
    except HdockError as error:
        report = Report(FILE_NAME)
        report.problem("", str(error))
        return Loaded(None, None, None, Kind.LAB, report, has_mistakes=True)
    return check(content, engagement_id or directory.name)


def check(content: bytes, engagement_id: str) -> Loaded:
    """The same, with contents that are already read."""
    report = Report(FILE_NAME)
    table = None
    try:
        table = documents.versioned(documents.parse(content), _SCHEMA_VERSION, report)
    except HdockError as error:
        report.problem("", str(error))
    if table is None:
        return Loaded(content, None, None, Kind.LAB, report, has_mistakes=True)
    kind = _choice(table, "type", Kind, report)
    readable = _engagement(table, engagement_id, kind, report)
    engagement = None
    if not report.problems:
        engagement = readable
    _check_values(table, report)
    has_mistakes = bool(report.problems)
    if kind == Kind.AUDIT:
        _check_required(table, report)
    return Loaded(content, engagement, readable, kind or Kind.LAB, report, has_mistakes)


def read(workspace: Path) -> Engagement:
    """Raises `HdockError` if the file is damaged. An audit does not need to be ready."""
    loaded = load(workspace)
    if loaded.engagement is None:
        raise HdockError(
            "Cannot use {}: {}".format(
                workspace / FILE_NAME, "; ".join(str(problem) for problem in loaded.report.problems)
            )
        )
    return loaded.engagement


def write(workspace: Path, engagement: Engagement) -> None:
    """Writes the file of a new engagement."""
    documents.write(workspace / FILE_NAME, _to_yaml(engagement))


def rewritten(previous: bytes, engagement: Engagement) -> bytes:
    """The file with other data, keeping the fields that hdock does not know. Comments are lost.

    `previous` is what the file has now. Raises `HdockError` if it cannot be understood.
    """
    content = _to_yaml(engagement)
    _keep_unknown(documents.parse(previous), content)
    return documents.dump(content)


def identify_document(file: Path) -> Authorization:
    """Name and SHA-256 of the signed document, which is not copied anywhere."""
    path = paths.user_file(file)
    if not paths.is_file(path):
        raise HdockError("There is no file {}".format(file))
    try:
        with path.open("rb") as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()
    except OSError as error:
        raise HdockError("Cannot read {}: {}".format(file, error.strerror)) from error
    return Authorization(document=parse_text(path.name), sha256=digest)


def parse_text(text: str) -> str:
    """Raises `UsageError` if hdock would not accept it when reading the file."""
    if not is_showable(text):
        raise UsageError("{} {}".format(shown(text), NOT_SHOWABLE))
    return text


def check_texts(engagement: Engagement) -> None:
    """The same, with everything the user writes in an engagement."""
    authorization = engagement.authorization
    for text in (
        engagement.description,
        engagement.client,
        authorization.document,
        authorization.signer,
        authorization.emergency_contact,
    ):
        if text is not None:
            parse_text(text)


def parse_day(text: str, not_before: date | None = None, not_after: date | None = None) -> date:
    """Raises `UsageError` if it is not a date, or is not between those two, both included."""
    try:
        day = date.fromisoformat(text)
    except ValueError as error:
        raise UsageError("Write the date like 2027-01-31, not {}".format(shown(text))) from error
    if not_before is not None and day < not_before:
        raise UsageError("{} is before {}".format(day, not_before))
    if not_after is not None and day > not_after:
        raise UsageError("{} is after {}".format(day, not_after))
    return day


def _engagement(table: Table, expected_id: str, kind: Kind | None, report: Report) -> Engagement:
    """Whatever is damaged is None, and is in the report."""
    for field in table.unknown(_KEYS):
        report.warn(field, "is unknown, so it is ignored")
    tables = {}
    for key, known in _TABLES.items():
        tables[key] = table.table(key, required=key in ("dates", "image"))
        for field in tables[key].unknown(known):
            report.warn(field, "is unknown, so it is ignored")
    dates = tables["dates"]
    authorization = tables["authorization"]
    image = tables["image"]
    modes = image.texts("modes")
    if not image.entries("modes"):
        report.problem(image.path("modes"), "is missing")
    return Engagement(
        id=_id(table, expected_id, report),
        description=table.text("description", required=True),
        created_at=dates.moment("created", required=True),
        image_tag=image.text("tag", required=True),
        image_id=image.text("id", required=True),
        modes=modes,
        base_digest=image.text("base_digest", required=True),
        image_built_at=image.moment("built_at", required=True),
        kind=kind,
        status=_choice(table, "status", Status, report),
        client=table.text("client"),
        start=dates.day("start"),
        expected_end=dates.day("expected_end"),
        closed_at=dates.moment("closed"),
        authorization=Authorization(
            document=authorization.text("document"),
            sha256=authorization.text("sha256"),
            signer=authorization.text("signer"),
            emergency_contact=authorization.text("emergency_contact"),
        ),
        source_ips=tables["source"].texts("ips"),
        source_macs=tables["source"].texts("macs"),
    )


def _check_values(table: Table, report: Report) -> None:
    """The mistakes that do not damage the file, but prevent starting."""
    dates = table.table("dates")
    start = dates.day("start")
    end = dates.day("expected_end")
    if start is not None and end is not None and end < start:
        report.problem(dates.path("expected_end"), "is before the start")
    authorization = table.table("authorization")
    digest = authorization.text("sha256")
    if digest is not None and _SHA256.fullmatch(digest) is None:
        report.problem(
            authorization.path("sha256"), "must be 64 hexadecimal digits: {}".format(shown(digest))
        )
    _check_source(table.table("source"), report)


def _check_required(table: Table, report: Report) -> None:
    """What an audit cannot do without."""
    authorization = table.table("authorization")
    texts = [(table, "client"), *((authorization, key) for key in _TABLES["authorization"])]
    for place, key in texts:
        value = place.text(key)
        if value is None or not value.strip():
            report.problem(place.path(key), "is required in an audit")
    dates = table.table("dates")
    for key in ("start", "expected_end"):
        if dates.day(key) is None:
            report.problem(dates.path(key), "is required in an audit")


def _check_source(source: Table, report: Report) -> None:
    for key, is_valid in (("ips", is_ip), ("macs", is_mac)):
        for value in source.texts(key):
            if not is_valid(value):
                report.problem(source.path(key), "has one that is not valid: " + shown(value))


def _id(table: Table, expected: str, report: Report) -> str | None:
    found = table.text("id", required=True)
    if found is None:
        return None
    try:
        paths.validate_engagement_id(found)
    except UsageError as error:
        report.problem("id", "is not valid. {}".format(error))
        return None
    if found != expected:
        report.problem("id", "is {} and the directory is {}".format(shown(found), shown(expected)))
    return found


def _choice[Choice: StrEnum](
    table: Table, key: str, options: type[Choice], report: Report
) -> Choice | None:
    found = table.text(key, required=True)
    if found is None:
        return None
    if found not in list(options):
        report.problem(key, "must be one of: {}. It is {}".format(", ".join(options), shown(found)))
        return None
    return options(found)


def _to_yaml(engagement: Engagement) -> dict[str, Any]:
    """An audit has every field, so that the user can fill in the empty ones. A lab does not."""
    closed_at = engagement.closed_at
    if closed_at is not None:
        closed_at = closed_at.isoformat()
    authorization = engagement.authorization
    content = {
        "schema_version": _SCHEMA_VERSION,
        "id": engagement.id,
        "type": engagement.kind.value,
        "client": engagement.client,
        "description": engagement.description,
        "dates": {
            "created": engagement.created_at.isoformat(),
            "start": engagement.start,
            "expected_end": engagement.expected_end,
            "closed": closed_at,
        },
        "authorization": {
            "document": authorization.document,
            "sha256": authorization.sha256,
            "signer": authorization.signer,
            "emergency_contact": authorization.emergency_contact,
        },
        "source": {"ips": list(engagement.source_ips), "macs": list(engagement.source_macs)},
        "image": {
            "tag": engagement.image_tag,
            "id": engagement.image_id,
            "base_digest": engagement.base_digest,
            "modes": list(engagement.modes),
            "built_at": engagement.image_built_at.isoformat(),
        },
        "status": engagement.status.value,
    }
    if engagement.kind == Kind.AUDIT:
        return content
    for key in _TABLES:
        content[key] = _without_empty(content[key])
    return _without_empty(content)


def _without_empty(table: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in table.items() if value not in (None, [], {})}


def _keep_unknown(previous: dict[Any, Any], content: dict[str, Any]) -> None:
    """Adds to `content` what is in `previous` and hdock does not know."""
    for key, value in previous.items():
        if key not in _KEYS:
            content[key] = value
        elif key in _TABLES and isinstance(value, dict):
            unknown = {name: item for name, item in value.items() if name not in _TABLES[key]}
            if unknown:
                content.setdefault(key, {}).update(unknown)
