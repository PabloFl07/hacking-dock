"""hdock performance diagnostics with real Podman.

    uv run python tests/benchmark.py

It uses the test names and temporary directories of the system tests, and deletes what it
creates. It marks what exceeds its limit, but only exits with 1 if it could not measure.
"""

import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

import pytest
from real_podman import (
    RealHdock,
    Shell,
    find_leftovers,
    podman,
    remove_test_images,
    wait_until,
)

REPETITIONS = 5
COMMANDS = 100
ENGAGEMENTS = 50
NAME = "lab-measure"

# Phase 1 limits, in seconds and bytes.
LIMITS = {
    "Log, per command": 0.050,
    "ls with 50 engagements": 1.0,
    "Opening the shell": 2.0,
    "hdock --help": 0.5,
    "Image size": 2 * 10**9,
}
SIZE = "Image size"


@dataclass(frozen=True)
class Measure:
    name: str
    values: list[float]

    @property
    def median(self):
        return statistics.median(self.values)


def main():
    leftovers = find_leftovers()
    if leftovers is not None:
        print(leftovers, file=sys.stderr)
        return 1
    with tempfile.TemporaryDirectory(prefix="hdock-benchmark-") as directory:
        hdock = RealHdock(Path(directory))
        try:
            show(measure_all(hdock))
        finally:
            hdock.close()
            remove_test_images()
    return 0


def measure_all(hdock):
    announce("Building the image, with whatever cache there is")
    build = Measure("build --cache", [timed(hdock, "build", "light", "--cache")])
    tag = hdock.run("images").stdout.splitlines()[1].split()[0]
    size = int(podman("image", "inspect", "--format", "{{.Size}}", tag).stdout)

    announce("Measuring the commands")
    steps = {name: [] for name in ("create", "start", "stop", "rm")}
    for _ in range(REPETITIONS):
        started = time.perf_counter()
        workspace = hdock.create(NAME)
        steps["create"].append(time.perf_counter() - started)
        steps["start"].append(timed(hdock, "start", NAME))
        steps["stop"].append(timed(hdock, "stop", NAME))
        steps["rm"].append(timed(hdock, "rm", NAME, "--yes"))
        shutil.rmtree(workspace)
    help_times = [timed(hdock, "--help") for _ in range(REPETITIONS)]

    announce("Measuring the shell and the log")
    workspace = hdock.create(NAME)
    timed(hdock, "start", NAME)
    openings = [opening_time(hdock, workspace, number) for number in range(REPETITIONS)]
    recorded = commands_time(hdock.shell(NAME), workspace, "with")
    plain_shell = hdock.shell(NAME)
    plain_shell.run("true")
    plain_shell.send(
        "preexec_functions=(${preexec_functions:#_hdock_preexec}) "
        "precmd_functions=(${precmd_functions:#_hdock_precmd})\r"
    )
    plain = commands_time(plain_shell, workspace, "without")

    announce("Measuring ls")
    copy_engagements(workspace)
    listings = [timed(hdock, "ls") for _ in range(REPETITIONS)]
    if len(hdock.run("ls").stdout.splitlines()) != ENGAGEMENTS + 1:
        pytest.fail("ls does not show the {} test engagements".format(ENGAGEMENTS))

    return [
        Measure("hdock --help", help_times),
        *(Measure(name, values) for name, values in steps.items()),
        Measure("Opening the shell", openings),
        Measure("Log, per command", [(recorded - plain) / COMMANDS]),
        Measure("ls with 50 engagements", listings),
        build,
        Measure(SIZE, [size]),
    ]


def timed(hdock, *args):
    """Seconds an hdock command takes. If it fails, there is no measurement."""
    started = time.perf_counter()
    result = hdock.run(*args)
    elapsed = time.perf_counter() - started
    if result.returncode != 0:
        pytest.fail("hdock {} failed:\n{}".format(" ".join(args), result.stderr))
    return elapsed


def opening_time(hdock, workspace, number):
    """Time until the shell runs the first thing typed."""
    ready = workspace / "ready-{}".format(number)
    started = time.perf_counter()
    shell: Shell = hdock.shell(NAME)
    shell.send(": > /workspace/{}\r".format(ready.name))
    while not ready.exists():
        if time.perf_counter() - started > 30:
            pytest.fail("The shell did not open:\n" + shell.text)
        time.sleep(0.002)
    elapsed = time.perf_counter() - started
    shell.send("exit\r")
    shell.wait()
    return elapsed


def commands_time(shell, workspace, label):
    """Time between two files created before and after the commands."""
    first = workspace / "before-{}".format(label)
    last = workspace / "after-{}".format(label)
    shell.send(": > /workspace/{}\r".format(first.name))
    wait_until(first.exists, "the shell to respond")
    shell.send("true\r" * COMMANDS + ": > /workspace/{}\r".format(last.name))
    wait_until(last.exists, "the commands to finish", timeout=60)
    return (last.stat().st_mtime_ns - first.stat().st_mtime_ns) / 10**9


def copy_engagements(workspace):
    """Makes it up to 50 engagements with copies of the workspace, without a container."""
    contents = {
        name: (workspace / name).read_text(encoding="utf-8")
        for name in ("engagement.yaml", ".hdock")
    }
    for number in range(ENGAGEMENTS - 1):
        name = "lab-{:02d}".format(number)
        directory = workspace.parent / name
        directory.mkdir()
        for file, content in contents.items():
            (directory / file).write_text(content.replace(NAME, name), encoding="utf-8")


def show(measures):
    print("\n{:<24}{:>10}{:>10}{:>12}".format("MEASUREMENT", "MEDIAN", "WORST", "LIMIT"))
    exceeded = 0
    for measure in measures:
        limit = LIMITS.get(measure.name)
        mark = " "
        limit_text = "-"
        if limit is not None:
            mark = "✔"
            limit_text = "< " + text(measure.name, limit)
            if measure.median >= limit:
                mark = "✘"
                exceeded += 1
        print(
            "{} {:<22}{:>10}{:>10}{:>12}".format(
                mark,
                measure.name,
                text(measure.name, measure.median),
                text(measure.name, max(measure.values)),
                limit_text,
            )
        )
    if exceeded == 0:
        print("\nEverything is within its limits.")
    else:
        print("\nMeasurements over their limit: {}".format(exceeded))


def text(name, value):
    if name == SIZE:
        return "{:.0f} MB".format(value / 10**6)
    if value < 0.1:
        return "{:.1f} ms".format(value * 1000)
    return "{:.2f} s".format(value)


def announce(message):
    print(message + "…", file=sys.stderr)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except FileNotFoundError as error:
        print("Cannot measure: {} is missing".format(error.filename), file=sys.stderr)
        sys.exit(1)
    except (pytest.fail.Exception, AssertionError, subprocess.SubprocessError) as error:
        print("Cannot measure: {}".format(error), file=sys.stderr)
        sys.exit(1)
