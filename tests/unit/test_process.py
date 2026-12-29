import os
import subprocess
import sys
import time

import pytest

from hdock.core import process
from hdock.core.errors import HostError


def python(code):
    return [sys.executable, "-c", code]


@pytest.fixture
def started(monkeypatch):
    """Processes launched by `stream`, to check that none is left alive."""
    processes = []
    original = subprocess.Popen

    def spy(*args, **kwargs):
        created = original(*args, **kwargs)
        processes.append(created)
        return created

    monkeypatch.setattr(process.subprocess, "Popen", spy)
    return processes


def test_run_returns_output_and_exit_code_of_failed_program():
    """A program that fails returns its code and both of its outputs.

    Case: podman's error message is lost or mixed with the normal output.
    Affects: core.process.run
    How: process that writes to stdout and stderr and exits with 7.
    """
    code = "import sys; print('out'); print('err', file=sys.stderr); sys.exit(7)"
    assert process.run(python(code)) == process.Result(7, "out\n", "err\n")


@pytest.mark.parametrize(
    "call",
    [
        process.run,
        lambda args: process.stream(args, lambda line: None),
        process.interactive,
        process.launch,
    ],
)
def test_missing_program_is_a_host_error(call):
    """If a program is missing, the error says which one.

    Case: without podman installed, the user sees a FileNotFoundError traceback.
    Affects: core.process.run, core.process.stream, core.process.interactive, core.process.launch
    How: each function is called with an executable that does not exist.
    """
    with pytest.raises(HostError, match="missing-program"):
        call(["missing-program"])


def test_run_accepts_output_that_is_not_utf8():
    """Output with invalid bytes does not prevent reading the rest.

    Case: a file name in another encoding makes reading the output fail.
    Affects: core.process.run
    How: process that writes a 0xff byte between two letters.
    """
    result = process.run(python("import sys; sys.stdout.buffer.write(b'a\\xffb')"))
    assert result.stdout == "a\ufffdb"


def test_stream_delivers_lines_before_program_ends(tmp_path):
    """Lines arrive while the program is still running.

    Case: the build output piles up and nothing is seen until the end.
    Affects: core.process.stream
    How: the process writes a line and does not finish until on_line creates a file; if the
        line did not arrive in time, it would exit with 1.
    """
    flag = tmp_path / "received"
    code = (
        "import pathlib, sys, time\n"
        "print('first', flush=True)\n"
        "for _ in range(500):\n"
        "    if pathlib.Path(sys.argv[1]).exists():\n"
        "        sys.exit(0)\n"
        "    time.sleep(0.01)\n"
        "sys.exit(1)\n"
    )
    exit_code = process.stream([*python(code), str(flag)], lambda line: flag.touch())
    assert exit_code == 0


def test_stream_keeps_order_of_both_outputs():
    """Errors appear in their place among the other lines.

    Case: apt's error comes out separated from the build step that caused it.
    Affects: core.process.stream
    How: process that alternates stdout and stderr and exits with 3.
    """
    code = (
        "import sys\n"
        "for i in range(3):\n"
        "    print('out', i, flush=True)\n"
        "    print('err', i, file=sys.stderr, flush=True)\n"
        "sys.exit(3)\n"
    )
    lines = []
    exit_code = process.stream(python(code), lines.append)
    assert exit_code == 3
    assert lines == ["out 0", "err 0", "out 1", "err 1", "out 2", "err 2"]


def test_stream_lets_program_finish_after_interrupt(started):
    """With Ctrl+C, the program has time to finish by itself.

    Case: podman is killed instantly and leaves intermediate containers.
    Affects: core.process.stream
    How: on_line raises KeyboardInterrupt; the process, on being told to stop, takes a moment
        and ends with 5.
    """

    def interrupt(line):
        raise KeyboardInterrupt

    code = (
        "import signal, sys, time\n"
        "def end(*args):\n"
        "    time.sleep(0.2)\n"
        "    sys.exit(5)\n"
        "signal.signal(signal.SIGTERM, end)\n"
        "print('x', flush=True)\n"
        "time.sleep(30)\n"
    )
    with pytest.raises(KeyboardInterrupt):
        process.stream(python(code), interrupt)
    assert started[0].returncode == 5


@pytest.mark.parametrize("name", ["run", "stream"])
def test_ctrl_c_of_the_terminal_does_not_reach_the_program(name):
    """What runs in another thread survives a Ctrl+C meant for the editor or a shell.

    Case: Ctrl+C in the editor cancels the build that goes on in the background of the TUI.
    Affects: core.process.run, core.process.stream
    How: a process group that ignores SIGINT itself, as the TUI does while it lends the terminal,
        gets one while the program runs. The program restores SIGINT and has nothing in stdin.
    """
    script = (
        "import os, signal, sys, threading, time\n"
        "from hdock.core import process\n"
        "signal.signal(signal.SIGINT, lambda *args: None)\n"
        "code = '''import signal, sys, time\n"
        "signal.signal(signal.SIGINT, signal.SIG_DFL)\n"
        "assert sys.stdin.read() == str()\n"
        "time.sleep(0.6)\n"
        "sys.exit(7)'''\n"
        "found = []\n"
        "args = [sys.executable, '-c', code]\n"
        "def work():\n"
        "    if sys.argv[1] == 'run':\n"
        "        found.append(process.run(args).exit_code)\n"
        "    else:\n"
        "        found.append(process.stream(args, print))\n"
        "thread = threading.Thread(target=work)\n"
        "thread.start()\n"
        "time.sleep(0.4)\n"
        "os.killpg(0, signal.SIGINT)\n"
        "thread.join()\n"
        "sys.exit(found[0])\n"
    )
    ended = subprocess.run([*python(script), name], start_new_session=True, timeout=20)
    assert ended.returncode == 7


@pytest.mark.parametrize("error", [KeyboardInterrupt, RuntimeError])
def test_stream_kills_program_that_does_not_stop(started, monkeypatch, error):
    """No process is left alive even if it ignores signals.

    Case: after cancelling, the build goes on in the background or the CLI hangs.
    Affects: core.process.stream
    How: process that ignores SIGINT and SIGTERM; on_line fails and the wait is cut to 0.2 s.
    """

    def fail(line):
        raise error

    monkeypatch.setattr(process, "STOP_TIMEOUT", 0.2)
    code = (
        "import signal, time\n"
        "signal.signal(signal.SIGINT, signal.SIG_IGN)\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "print('x', flush=True)\n"
        "time.sleep(30)\n"
    )
    start = time.monotonic()
    with pytest.raises(error):
        process.stream(python(code), fail)
    assert started[0].returncode == -9
    assert time.monotonic() - start < 10


def test_interactive_waits_after_interrupt(monkeypatch, tmp_path):
    """With Ctrl+C, it waits for the program to finish before exiting.

    Case: hdock exits with pacman still writing, or tries to kill a root process.
    Affects: core.process.interactive
    How: the first wait gets KeyboardInterrupt and the process creates a file when it finishes.
    """
    done = tmp_path / "finished"
    original = subprocess.Popen.wait
    pending = [KeyboardInterrupt]

    def wait(self, *args, **kwargs):
        if pending:
            raise pending.pop()
        return original(self, *args, **kwargs)

    monkeypatch.setattr(subprocess.Popen, "wait", wait)
    code = "import pathlib, sys, time; time.sleep(0.2); pathlib.Path(sys.argv[1]).touch()"
    with pytest.raises(KeyboardInterrupt):
        process.interactive([*python(code), str(done)])
    assert done.exists()


def test_launch_sees_a_program_that_fails_at_once():
    """If the program ends soon, its exit code is known.

    Case: no file manager can open the directory, and nothing says so.
    Affects: core.process.launch
    How: a process that exits with 4.
    """
    assert process.launch(python("import sys; sys.exit(4)")) == 4


def test_launched_program_goes_on_by_itself(monkeypatch, tmp_path, capfd):
    """What is launched is not waited for, and has nothing to do with the terminal of hdock.

    Case: closing the terminal closes the file manager, or its messages break the interface.
    Affects: core.process.launch
    How: a process that writes, says its session and ends later than it is watched.
    """
    monkeypatch.setattr(process, "LAUNCH_TIME", 0.2)
    session = tmp_path / "session"
    code = (
        "import os, pathlib, sys, time\n"
        "print('out', flush=True)\n"
        "print('err', file=sys.stderr, flush=True)\n"
        "time.sleep(0.6)\n"
        "pathlib.Path(sys.argv[1]).write_text(str(os.getsid(0)))\n"
    )
    assert process.launch([*python(code), str(session)]) is None
    assert not session.exists()
    deadline = time.monotonic() + 10
    while not session.exists() or not session.read_text():
        assert time.monotonic() < deadline
        time.sleep(0.01)
    assert int(session.read_text()) != os.getsid(0)
    assert capfd.readouterr() == ("", "")
