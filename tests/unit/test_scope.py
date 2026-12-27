"""`scope.yaml`: which scopes are accepted and what is said about the others."""

import socket

import pytest
import yaml

from hdock.core import scope

WINDOW = {"days": ["mon"], "hours": "09:00-14:00", "timezone": "Europe/Madrid"}


def target(kind, value, **others):
    return {"type": kind, "value": value, **others}


@pytest.fixture
def check(tmp_path):
    """Writes a scope and checks it. Returns the scope, the problems and the warnings."""

    def run(audit=False, **content):
        content = {"schema_version": 1, **content}
        (tmp_path / "scope.yaml").write_text(yaml.safe_dump(content), encoding="utf-8")
        checked = scope.load(tmp_path, audit)
        return checked.scope, checked.report.problems, checked.report.warnings

    return run


def fields(problems):
    return [problem.field for problem in problems]


def test_valid_scope_is_read_whole(check):
    """A complete scope is accepted for an audit, with everything it says.

    Case: a field is accepted but lost, and the summary before the shell does not show it.
    Affects: core.scope.load
    How: a target of each type, an exclusion, the window and a restriction.
    """
    found, problems, warnings = check(
        audit=True,
        targets=[
            target("ip", "192.0.2.10", mac="00:00:5e:00:53:01", note="Server"),
            target("cidr", "2001:db8::/32"),
            target("domain", "*.example.com"),
            target("ssid", "Guests"),
            target("app", "https://app.example.com/"),
        ],
        excluded=[target("ip", "198.51.100.1")],
        window=WINDOW,
        restrictions=["No denial of service"],
    )
    assert (problems, warnings) == ([], [])
    assert [str(item.type) for item in found.targets] == ["ip", "cidr", "domain", "ssid", "app"]
    assert found.targets[0].mac == "00:00:5e:00:53:01"
    assert found.targets[0].note == "Server"
    assert found.excluded[0].value == "198.51.100.1"
    assert found.window == scope.Window(("mon",), "09:00-14:00", "Europe/Madrid")
    assert found.restrictions == ("No denial of service",)


@pytest.mark.parametrize(
    ("entry", "reason"),
    [
        (target("ip", "192.0.2.300"), "not an IP address"),
        (target("ip", "192.0.2.0/24"), "the type is cidr"),
        (target("cidr", "192.0.2.5/24"), "192.0.2.0/24"),
        (target("cidr", "192.0.2.5"), "not a range"),
        (target("cidr", "fe80::%eth0/64"), "not a range"),
        (target("domain", "https://example.com"), "the type is app"),
        (target("domain", "192.0.2.1"), "not a domain"),
        (target("domain", "www.*.example.com"), "not a domain"),
        (target("domain", "a..example.com"), "not a domain"),
        (target("domain", "a" * 64 + ".example.com"), "not a domain"),
        (target("ssid", " "), "is empty"),
        (target("url", "https://example.com"), "must be one of"),
        (target("ip", 3221226000), "in quotes"),
        (target("ip", "192.0.2.1", mac=8846009755), "in quotes"),
        (target("ip", "192.0.2.1", mac="00:00:5e:00:53"), "not a MAC"),
        (target("ip", "192.0.2.1", port=80), "is unknown"),
        ({"type": "ip"}, "is missing"),
        ("192.0.2.1", "must have fields"),
        (None, "is empty"),
    ],
)
def test_invalid_target_is_explained(check, entry, reason):
    """A target that is not what its type says is a problem, with its place and its reason.

    Case: a range with a typo authorizes other machines, or a MAC without quotes, which YAML
        reads as a number, is stored as something else.
    Affects: core.scope.load
    How: one wrong entry after a valid one.
    """
    _, problems, _ = check(targets=[target("ip", "198.51.100.1"), entry])
    assert len(problems) == 1
    assert problems[0].field.startswith("targets[1]")
    assert reason in str(problems[0])


@pytest.mark.parametrize(
    ("wanted", "excluded", "outcome"),
    [
        (("ip", "192.0.2.10"), ("cidr", "192.0.2.0/24"), "problem"),
        (("ip", "192.0.2.10"), ("ip", "192.0.2.10"), "problem"),
        (("cidr", "192.0.2.128/25"), ("cidr", "192.0.2.0/24"), "problem"),
        (("cidr", "192.0.2.0/24"), ("cidr", "192.0.2.128/25"), "warning"),
        (("cidr", "192.0.2.0/24"), ("ip", "192.0.2.10"), "warning"),
        (("ip", "198.51.100.1"), ("cidr", "192.0.2.0/24"), "nothing"),
        (("ip", "2001:db8::1"), ("cidr", "2001:db8::/32"), "problem"),
        (("ip", "2001:db8::1"), ("cidr", "0.0.0.0/0"), "nothing"),
        (("domain", "www.example.com"), ("domain", "*.example.com"), "problem"),
        (("domain", "www.example.com"), ("domain", "example.com"), "nothing"),
        (("domain", "example.com"), ("domain", "*.example.com"), "nothing"),
        (("domain", "WWW.Example.com."), ("domain", "www.example.com"), "problem"),
        (("domain", "año.example.com"), ("domain", "xn--ao-zja.example.com"), "problem"),
        (("domain", "*.dev.example.com"), ("domain", "*.example.com"), "problem"),
        (("domain", "*.example.com"), ("domain", "www.example.com"), "warning"),
        (("domain", "notexample.com"), ("domain", "*.example.com"), "nothing"),
        (("ssid", "Guests"), ("ssid", "Guests"), "problem"),
        (("ssid", "Guests"), ("ssid", "guests"), "nothing"),
        (("ssid", "example.com"), ("domain", "example.com"), "nothing"),
    ],
)
def test_exclusion_wins(check, wanted, excluded, outcome):
    """A target inside an exclusion is a problem, and one that contains it, a warning.

    Case: something the client forbade is accepted as authorized.
    Affects: core.scope.load
    How: a target and an exclusion: ranges, both IP versions, domains written in several ways,
        and names of networks.
    """
    _, problems, warnings = check(targets=[target(*wanted)], excluded=[target(*excluded)])
    assert bool(problems) == (outcome == "problem")
    assert bool(warnings) == (outcome == "warning")
    assert fields(problems + warnings) in ([], ["targets[0]"])


@pytest.mark.parametrize(
    ("wanted", "excluded", "outcome"),
    [
        # The whole host is excluded.
        (("app", "https://admin.example.com/panel"), ("domain", "admin.example.com"), "problem"),
        (("app", "https://admin.example.com/panel"), ("domain", "*.example.com"), "problem"),
        (("app", "https://example.com"), ("domain", "*.example.com"), "nothing"),
        (("app", "https://me@admin.example.com"), ("domain", "admin.example.com"), "problem"),
        (("app", "https://192.0.2.5:8443"), ("ip", "192.0.2.5"), "problem"),
        (("app", "https://192.0.2.5:8443"), ("cidr", "192.0.2.0/24"), "problem"),
        (("app", "https://[2001:db8::5]/"), ("cidr", "2001:db8::/32"), "problem"),
        (("app", "https://192.0.2.5"), ("domain", "example.com"), "nothing"),
        # Only a part of the host is excluded.
        (("domain", "*.example.com"), ("app", "https://pay.example.com"), "warning"),
        (("domain", "pay.example.com"), ("app", "https://pay.example.com/a?id=1"), "warning"),
        (("cidr", "192.0.2.0/24"), ("app", "https://192.0.2.5"), "warning"),
        (("domain", "other.example.com"), ("app", "https://pay.example.com"), "nothing"),
        # The same URL, written in another way.
        (("app", "https://app.example.com"), ("app", "HTTPS://APP.example.com:443/#x"), "problem"),
        (
            ("app", "https://x.example.com/%61dmin/"),
            ("app", "https://x.example.com/admin"),
            "problem",
        ),
        (("app", "https://x.example.com"), ("app", "http://x.example.com"), "nothing"),
        (("app", "https://x.example.com"), ("app", "https://x.example.com:8443"), "nothing"),
        # What hangs from a URL.
        (
            ("app", "https://x.example.com/admin/users"),
            ("app", "https://x.example.com/admin"),
            "problem",
        ),
        (
            ("app", "https://x.example.com/a/../admin"),
            ("app", "https://x.example.com/admin"),
            "problem",
        ),
        (
            ("app", "https://x.example.com/admin?a=1"),
            ("app", "https://x.example.com/admin"),
            "problem",
        ),
        (
            ("app", "https://x.example.com/administrator"),
            ("app", "https://x.example.com/admin"),
            "nothing",
        ),
        (("app", "https://x.example.com/Admin"), ("app", "https://x.example.com/admin"), "nothing"),
        (("app", "https://x.example.com/"), ("app", "https://x.example.com/admin"), "warning"),
        (
            ("app", "https://x.example.com/a?id=2"),
            ("app", "https://x.example.com/a?id=1"),
            "nothing",
        ),
        (("app", "https://x.example.com/a/b"), ("app", "https://x.example.com/a?id=1"), "nothing"),
        (("app", "https://x.example.com/a"), ("app", "https://x.example.com/a?id=1"), "warning"),
        # Any other text.
        (("app", "Intranet CRM"), ("app", "Intranet CRM"), "problem"),
        (("app", "Intranet CRM"), ("app", "https://x.example.com"), "nothing"),
        (("app", "com.example.app"), ("domain", "*.example.app"), "nothing"),
    ],
)
def test_exclusion_reaches_the_urls(check, wanted, excluded, outcome):
    """A URL is compared by its host with domains and addresses, and by its path with others.

    Case: `admin.example.com` is excluded and `https://admin.example.com/panel` is tested, because
        nothing said that one was inside the other.
    Affects: core.scope.load, core.urls
    How: a target and an exclusion, at least one of them an app.
    """
    _, problems, warnings = check(targets=[target(*wanted)], excluded=[target(*excluded)])
    assert bool(problems) == (outcome == "problem")
    assert bool(warnings) == (outcome == "warning")


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        ("admin.example.com/panel", "has no scheme"),
        ("me@admin.example.com/panel", "has no scheme"),
        ("admin.example.com:8443 (old)", "has no scheme"),
        ("192.0.2.5:8443", "has no scheme"),
        ("[2001:db8::5]/panel", "has no scheme"),
        ("intranet:8080", "has no scheme"),
        ("192.0.2.5", "Its type is ip"),
        ("192.0.2.0/24", "Its type is ip"),
        ("2001:db8::5", "Its type is ip"),
        ("https://", "is not a URL"),
        ("https://example.com:99999", "is not a URL"),
        ("https://[2001:db8::5", "is not a URL"),
        ("https://192.0.2.300", "is not a URL"),
        ("https://*.example.com", "is not a URL"),
        (" https://example.com", "is not a URL"),
        ("https://example.com\\@example.org", "is not a URL"),
        ("CRM (https://example.com)", "is not a URL"),
    ],
)
def test_address_that_cannot_be_compared_is_a_problem(check, value, reason):
    """An app that is an address, but not a whole URL, is rejected with its reason.

    Case: `admin.example.com/panel` is taken as a name, and its exclusion is never applied.
    Affects: core.scope.load, core.urls
    How: URLs without a scheme, addresses alone and URLs without a valid host.
    """
    _, problems, _ = check(targets=[target("app", value)])
    assert fields(problems) == ["targets[0].value"]
    assert reason in str(problems[0])


@pytest.mark.parametrize("value", ["com.example.app", "CRM interno", "CRM/ERP", "Portal: v2", "?"])
def test_name_of_an_application_is_accepted(check, value):
    """An app does not need to be a URL.

    Case: the scope of a mobile application cannot be written.
    Affects: core.scope.load
    How: a package, and names with spaces and with the separators of a URL.
    """
    found, problems, _ = check(targets=[target("app", value)])
    assert problems == []
    assert found.targets[0].value == value


def test_typo_in_a_field_is_a_problem(check):
    """An unknown field is not ignored, because it may be an exclusion.

    Case: `exluded` leaves the scope without exclusions and nobody notices.
    Affects: core.scope.load
    How: the typo in the first level and another one in the window.
    """
    _, problems, _ = check(exluded=[target("ip", "192.0.2.1")], window={"day": ["mon"]})
    assert fields(problems) == ["exluded", "window.day"]


@pytest.mark.parametrize(
    ("window", "wrong"),
    [
        ({"hours": "22:00-06:00"}, []),
        ({"hours": "00:00-24:00"}, []),
        ({"hours": "25:00-26:00"}, ["window.hours"]),
        ({"hours": "9:00-14:00"}, ["window.hours"]),
        ({"hours": "09:00-09:00"}, ["window.hours"]),
        ({"hours": 540}, ["window.hours"]),
        ({"days": ["monday"]}, ["window.days"]),
        ({"days": "mon"}, ["window.days"]),
        ({"timezone": "Europe/Atlantis"}, ["window.timezone"]),
        ({"timezone": "Europe"}, ["window.timezone"]),
        ({"timezone": "../../etc/passwd"}, ["window.timezone"]),
    ],
)
def test_window_is_checked(check, window, wrong):
    """The window only accepts days, hours and time zones that exist.

    Case: a window that means nothing is taken as authorized hours.
    Affects: core.scope.load
    How: each field with valid and invalid values, the rest empty.
    """
    _, problems, _ = check(window=window)
    assert fields(problems) == wrong


@pytest.mark.parametrize(
    "window",
    [None, {"days": [], "hours": None, "timezone": None}],
)
def test_empty_scope_is_only_enough_for_a_lab(check, window):
    """An empty scope is a warning in a lab, and a problem for each missing part in an audit.

    Case: an audit starts without saying what may be tested, or labs need paperwork.
    Affects: core.scope.load
    How: the same empty scope as both, without a window and with an empty one.
    """
    _, problems, warnings = check(targets=[], window=window)
    assert (problems, fields(warnings)) == ([], ["targets"])
    found, problems, _ = check(audit=True, targets=[], window=window)
    assert found is not None
    assert sorted(fields(problems)) == [
        "targets",
        "window.days",
        "window.hours",
        "window.timezone",
    ]


def test_checking_generates_no_traffic(check, monkeypatch):
    """Domains are not resolved.

    Case: just looking at the scope sends queries about the client to a DNS server.
    Affects: core.scope.load
    How: any use of the network fails the test.
    """

    def fail(*args, **options):
        pytest.fail("It used the network")

    for name in ("socket", "getaddrinfo", "gethostbyname", "create_connection"):
        monkeypatch.setattr(socket, name, fail)
    _, problems, _ = check(
        targets=[target("domain", "www.example.com"), target("app", "https://example.com")]
    )
    assert problems == []


def test_missing_scope_is_a_problem(tmp_path):
    """Without the file there is no scope, not even in a lab.

    Case: it is deleted from the container, and it looks like a scope without limits.
    Affects: core.scope.load
    How: an empty directory.
    """
    checked = scope.load(tmp_path, audit=False)
    assert (checked.content, checked.scope) == (None, None)
    assert [str(problem) for problem in checked.report.problems] == ["it is missing"]
