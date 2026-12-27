from hdock.core import clock


def test_clock_includes_time_zone():
    """The time in the log carries the host's time zone.

    Case: times without a zone, which cannot be compared with those in commands.jsonl.
    Affects: core.clock.now
    How: the real time is requested and its zone is checked.
    """
    assert clock.now().utcoffset() is not None
