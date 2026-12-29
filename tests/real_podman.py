"""Fixtures for the tests with real Podman. They only create and delete `hdock-test` items."""

import json
import os
import pty
import re
import select
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

LAUNCHER = Path(__file__).parent / "launcher.py"
PREFIX = "hdock-test-"
IMAGE_LABEL = "io.hdock-test.managed"
_ESCAPES = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07|\x1b[=>()][A-Z0-9]?")


def podman(*args, check=True):
    """Runs the user's Podman. With `check`, the test fails if Podman fails."""
    result = subprocess.run(["podman", *args], capture_output=True, text=True, timeout=120)
    if check and result.returncode != 0:
        pytest.fail("podman {} failed:\n{}".format(" ".join(args), result.stderr))
    return result


def wait_until(condition, what, timeout=20):
    """Waits for the condition to be met and returns its value."""
    limit = time.monotonic() + timeout
    while time.monotonic() < limit:
        value = condition()
        if value:
            return value
        time.sleep(0.05)
    pytest.fail("Timed out after {} s waiting for {}".format(timeout, what))


def is_running(*args):
    """Whether a process with those exact arguments is on the machine, containers included."""
    wanted = "\0".join(args) + "\0"
    for file in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            if file.read_text(errors="replace") == wanted:
                return True
        except OSError:
            continue
    return False


def _own_terminal():
    """As a terminal leaves it for the program."""
    # The terminal becomes the process's own: on closing, it receives SIGHUP.
    os.close(os.open(os.ttyname(0), os.O_RDWR))
    # If the tests run in the background of a script, Ctrl+C is inherited as ignored.
    signal.signal(signal.SIGINT, signal.SIG_DFL)


class Terminal:
    """Program opened in a simulated terminal, as if a person were using it."""

    def __init__(self, args, env):
        self._output = b""
        self._closed = False
        self._master, slave = pty.openpty()
        self._process = subprocess.Popen(
            args,
            stdin=slave,
            stdout=slave,
            stderr=slave,
            env=env,
            start_new_session=True,
            preexec_fn=_own_terminal,
        )
        os.close(slave)
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self):
        while not self._closed:
            # With a pending read, closing the terminal would have no effect.
            if not select.select([self._master], [], [], 0.05)[0]:
                continue
            try:
                data = os.read(self._master, 4096)
            except OSError:
                return
            if not data:
                return
            self._output += data

    @property
    def text(self):
        return _ESCAPES.sub("", self._output.decode(errors="replace"))

    def send(self, text):
        os.write(self._master, text.encode())

    def expect(self, text, timeout=20):
        try:
            wait_until(lambda: text in self.text, "{!r} to appear".format(text), timeout)
        except pytest.fail.Exception:
            print(self.text)
            raise

    def wait(self, timeout=30):
        """Waits for it to finish and returns its exit code."""
        code = self._process.wait(timeout)
        self._reader.join(2)
        return code

    def hang_up(self):
        """Closes the window abruptly."""
        self._close_master()
        self._process.wait(10)

    def close(self):
        if self._process.poll() is None:
            self._process.kill()
            self._process.wait(10)
        self._close_master()

    def _close_master(self):
        if not self._closed:
            self._closed = True
            self._reader.join(5)
            os.close(self._master)


class Shell(Terminal):
    """A zsh of the container. `workspace` is the directory where its log is kept."""

    def __init__(self, args, env, workspace):
        super().__init__(args, env)
        self.workspace = workspace

    def run(self, command):
        """Types a command and waits for its end to be logged. Returns its code."""
        before = len(self._ends(command))
        self.send(command.replace("\n", "\r") + "\r")
        ends = wait_until(
            lambda: self._ends(command)[before:], "{!r} to finish\n{}".format(command, self.text)
        )
        return ends[0]["exit_code"]

    def _ends(self, command):
        entries = read_commands(self.workspace)
        ids = {entry["id"] for entry in entries if entry.get("cmd") == command}
        return [entry for entry in entries if entry["event"] == "end" and entry["id"] in ids]


def read_commands(workspace):
    """The lines of commands.jsonl. Fails if any is not valid JSON."""
    return _read_lines(workspace / "logs/history/commands.jsonl")


def read_actions(workspace):
    return [entry["action"] for entry in _read_lines(workspace / "logs/management.log")]


def _read_lines(file):
    if not file.exists():
        return []
    return [json.loads(line) for line in file.read_text(encoding="utf-8").splitlines()]


class RealHdock:
    """hdock with its own configuration and directories, on the user's Podman."""

    def __init__(self, directory, python=sys.executable):
        self.python = python
        self.workspaces = directory / "workspaces"
        self.shared = directory / "shared"
        config = directory / "config/hdock/config.toml"
        config.parent.mkdir(parents=True)
        config.write_text(
            'workspaces_dir = "{}"\nshared_dir = "{}"\n'.format(self.workspaces, self.shared),
            encoding="utf-8",
        )
        config.chmod(0o600)
        self.env = dict(os.environ, XDG_CONFIG_HOME=str(directory / "config"))
        self.env["TERM"] = "xterm-256color"
        self.env["HDOCK_TEST_LOG"] = str(directory / "workspaces.log")
        self._names = []
        self._terminals = []

    def run(self, *args, **env):
        return subprocess.run(
            self._command(args),
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            env=dict(self.env, **env),
            timeout=900,
        )

    def create(self, engagement_id):
        """Creates a `light` engagement and returns its workspace."""
        self._names.append(PREFIX + engagement_id)
        result = self.run("create", engagement_id, "--modes", "light")
        assert result.returncode == 0, result.stderr
        return self.workspaces / engagement_id

    def container(self, engagement_id):
        """Container data according to Podman, or `None` if it does not exist."""
        result = podman("container", "inspect", PREFIX + engagement_id, check=False)
        if result.returncode != 0:
            return None
        return json.loads(result.stdout)[0]

    def inside(self, engagement_id, *args):
        """Runs a program in the container, without going through hdock."""
        return podman("exec", PREFIX + engagement_id, *args, check=False)

    def terminal(self, *args):
        opened = Terminal(self._command(args), self.env)
        self._terminals.append(opened)
        return opened

    def shell(self, engagement_id):
        args = self._command(["shell", engagement_id])
        opened = Shell(args, self.env, self.workspaces / engagement_id)
        self._terminals.append(opened)
        return opened

    def bare_shell(self, image, workspace, *options):
        """zsh in its own container, for conditions hdock does not let you request."""
        name = PREFIX + "bare-" + workspace.name
        self._names.append(name)
        mount = "type=bind,source={},target=/workspace".format(workspace)
        args = ["podman", "run", "--rm", "--interactive", "--tty", "--pull=never", "--tz=local"]
        args.extend(["--name", name, "--mount", mount, *options, image, "zsh"])
        opened = Shell(args, self.env, workspace)
        self._terminals.append(opened)
        return opened

    def close(self):
        for terminal in self._terminals:
            terminal.close()
        for name in self._names:
            found = podman("container", "inspect", "--format", "{{.Id}}", name, check=False)
            if found.returncode == 0:
                podman("rm", "--force", "--time", "1", found.stdout.strip())

    def _command(self, args):
        return [str(self.python), str(LAUNCHER), *args]


def _test_images():
    listed = podman("images", "--no-trunc", "--quiet", "--filter", "label=" + IMAGE_LABEL)
    return sorted(set(listed.stdout.split()))


def _test_containers():
    listed = podman("ps", "--all", "--format", "{{.Names}}").stdout.split()
    return [name for name in listed if name.startswith(PREFIX)]


def find_leftovers():
    """Message with the leftovers of `hdock-test` and how to delete them, or `None` if none."""
    commands = []
    containers = _test_containers()
    if containers:
        commands.append("podman rm --force " + " ".join(containers))
    left = _test_images()
    if left:
        commands.append("podman rmi " + " ".join(left))
    if not commands:
        return None
    return (
        "There are hdock-test leftovers, from an interrupted run or from one in progress. "
        "To delete them:\n  " + "\n  ".join(commands)
    )


def remove_test_images():
    """Deletes the test images. Only if there were none at the start: they are ours."""
    for image in _test_images():
        podman("rmi", image, check=False)


@pytest.fixture(scope="session")
def clean_podman():
    """Checks that there are no leftovers and, at the end, deletes this run's images."""
    leftovers = find_leftovers()
    if leftovers is not None:
        pytest.exit(leftovers, returncode=1)
    yield
    remove_test_images()


@pytest.fixture(scope="session")
def light_image(clean_podman, tmp_path_factory):
    """Complete `light` image, without cache, shared by all tests."""
    result = RealHdock(tmp_path_factory.mktemp("build")).run("build", "light")
    if result.returncode != 0:
        pytest.exit("The build of the test image failed:\n" + result.stderr, returncode=1)
    tag = re.search(r"^Tag: +(\S+)$", result.stdout, re.MULTILINE)[1]
    return podman("image", "inspect", tag).stdout


@pytest.fixture
def image(light_image):
    """Data of the shared image according to Podman."""
    return json.loads(light_image)[0]


@pytest.fixture
def real(clean_podman, tmp_path):
    """hdock with a fresh configuration. Its containers are deleted at the end."""
    hdock = RealHdock(tmp_path)
    yield hdock
    hdock.close()
