"""Protection of the machine and fixtures common to every level."""

import io
import subprocess
import sys
import tempfile
from collections import namedtuple
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fake_podman import FakePodman
from real_podman import clean_podman, image, light_image, real  # noqa: F401

from hdock.cli import main
from hdock.core import engagements, host, images, journal, process
from hdock.core import workspaces as workspaces_module

_FORBIDDEN = {"podman", "sudo", "pacman"}
_REAL_POPEN = subprocess.Popen


@pytest.hookimpl(tryfirst=True)
def pytest_cmdline_main(config):
    """The tests with real Podman share an image and clean up after themselves: one process only.

    It runs before the one of pytest-xdist, which reads this option.
    """
    if config.option.markexpr.strip() != "not podman":
        config.option.numprocesses = 0


Outcome = namedtuple("Outcome", ["code", "out", "err"])


class _GuardedPopen(_REAL_POPEN):
    def __init__(self, args, *rest, **options):
        if Path(args[0]).name in _FORBIDDEN:
            pytest.fail("A test tried to run: {}".format(" ".join(args)))
        super().__init__(args, *rest, **options)


class _Keyboard(io.StringIO):
    """The user's answers. Asking endlessly fails the test instead of hanging it."""

    questions = 0

    def readline(self, *args):
        self.questions += 1
        if self.questions > 20:
            pytest.fail("hdock keeps asking")
        return super().readline(*args)


@pytest.fixture(autouse=True)
def isolated_home(request, tmp_path_factory, monkeypatch):
    """No test sees the user's real configuration, data or programs."""
    if request.node.get_closest_marker("podman") is not None:
        return None
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    for name in ("CONFIG_HOME", "DATA_HOME", "RUNTIME_DIR"):
        monkeypatch.delenv("XDG_" + name, raising=False)
    for name in ("TERM", "COLORTERM", "VISUAL", "EDITOR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LOGNAME", "tester")
    temporary = home / "tmp"
    temporary.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temporary))
    monkeypatch.setattr(host, "SUBUID_FILE", home / "subuid")
    monkeypatch.setattr(host, "SUBGID_FILE", home / "subgid")
    monkeypatch.setattr(subprocess, "Popen", _GuardedPopen)
    return home


@pytest.fixture
def podman(monkeypatch):
    fake = FakePodman()
    for name in ("run", "run_to_end", "stream", "interactive"):
        monkeypatch.setattr(process, name, getattr(fake, name))
    return fake


@pytest.fixture
def clock(monkeypatch):
    """Fixed clock. `clock.now` can be changed during the test."""

    class Clock:
        now = datetime.fromisoformat("2026-12-22T13:40:05.123456+01:00")

        def advance(self, **amount):
            self.now += timedelta(**amount)

    fixed = Clock()
    for module in (images, engagements, journal, workspaces_module):
        monkeypatch.setattr(module, "_now", lambda: fixed.now)
    return fixed


@pytest.fixture
def workspaces(isolated_home):
    return isolated_home / ".local/share/hdock/workspaces"


@pytest.fixture
def cli(monkeypatch, capsys):
    """Runs hdock as if from the terminal. `answers` is what the user types."""

    def run(*args, answers="", terminal=False):
        stdin = _Keyboard(answers)
        stdin.isatty = lambda: terminal
        monkeypatch.setattr(sys, "stdin", stdin)
        monkeypatch.setattr(sys, "argv", ["hdock", *args])
        capsys.readouterr()
        with pytest.raises(SystemExit) as exit_info:
            main.main()
        output = capsys.readouterr()
        return Outcome(exit_info.value.code or 0, output.out, output.err)

    return run
