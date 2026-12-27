import re
import shutil
import time
from datetime import datetime
from pathlib import Path

import pytest
from real_podman import PREFIX, is_running, podman, read_actions, read_commands, wait_until

pytestmark = [pytest.mark.podman, pytest.mark.usefixtures("light_image")]

WARNING = "LOG NOT AVAILABLE"


def test_commands_are_recorded_as_typed(real):
    """Each command is logged exactly as typed, with its real exit code (R22, R23).

    Case: the log changes the quotes, skips commands or records a plugin's code.
    Affects: resources/shell/logging.zsh
    How: special characters, multi-line loop, leading space, empty Enter, failures and a
        program cut off with Ctrl+C, in a simulated terminal.
    """
    workspace = real.create("lab-one")
    shell = real.shell("lab-one")
    typed = {
        "echo \"ñ 'x' \\\\ y\"": 0,
        "for i in 1 2; do\necho $i\ndone": 0,
        " echo space": 0,
        "false": 1,
        "(exit 7)": 7,
    }
    for command, code in typed.items():
        assert shell.run(command) == code
        shell.send("\r")

    shell.send("sleep 31.71\r")
    wait_until(lambda: is_running("sleep", "31.71"), "sleep to start")
    shell.send("\x03")
    wait_until(lambda: not is_running("sleep", "31.71"), "sleep to finish")
    assert shell.run("true") == 0
    shell.send("exit\r")
    assert shell.wait() == 0

    entries = read_commands(workspace)
    starts = [entry for entry in entries if entry["event"] == "start"]
    ends = {entry["id"]: entry["exit_code"] for entry in entries if entry["event"] == "end"}
    assert [entry["cmd"] for entry in starts] == [*typed, "sleep 31.71", "true", "exit"]
    assert len({entry["id"] for entry in starts}) == len(starts)
    # The one that closes the shell never has an end.
    assert list(ends) == [entry["id"] for entry in starts[:-1]]
    assert ends[starts[-3]["id"]] == 130


def test_recorded_time_is_the_host_time(real):
    """The time of the commands is the machine's, with its time zone (R24).

    Case: the container uses UTC and the evidence does not match the client's logs.
    Affects: resources/shell/logging.zsh, core.podman.create_container
    How: the time of a command is compared with the host's right after.
    """
    workspace = real.create("lab-one")
    real.shell("lab-one").run("true")
    now = datetime.now().astimezone()
    recorded = read_commands(workspace)[-1]["ts"]
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d", recorded)
    moment = datetime.fromisoformat(recorded)
    assert abs((now - moment).total_seconds()) <= 2
    assert moment.utcoffset() == now.utcoffset()


def test_two_terminals_do_not_mix(real):
    """Two shells open at the same time can be told apart in the log (R25).

    Case: it is unclear which terminal each command ran in, or their lines get mixed up.
    Affects: resources/shell/logging.zsh, core.engagements.open_shell
    How: two sessions that alternate different commands.
    """
    workspace = real.create("lab-one")
    shells = {"one": real.shell("lab-one"), "two": real.shell("lab-one")}
    for number in range(3):
        for name, shell in shells.items():
            shell.run("echo {} {}".format(name, number))
    sessions = {"one": set(), "two": set()}
    ids = []
    for entry in read_commands(workspace):
        if entry["event"] == "start":
            ids.append(entry["id"])
            sessions[entry["cmd"].split()[1]].add(entry["id"].rpartition("-")[0])
    assert len(set(ids)) == 6
    assert len(sessions["one"]) == len(sessions["two"]) == 1
    assert sessions["one"] != sessions["two"]


@pytest.mark.parametrize("problem", ["no directory", "read-only"])
def test_unavailable_log_is_visible(real, image, problem):
    """If it cannot be logged, each command warns and work can go on (R26).

    Case: hours of work go unlogged and nobody finds out until writing the report.
    Affects: resources/shell/logging.zsh
    How: the history directory does not exist, or is mounted read-only; the command leaves
        a file that proves it ran.
    """
    workspace = real.create("lab-one")
    history = workspace / "logs/history"
    options = []
    if problem == "no directory":
        shutil.rmtree(history)
    else:
        target = "type=bind,source={},target=/workspace/logs/history,readonly"
        options = ["--mount", target.format(history)]
    shell = real.bare_shell(image["Id"], workspace, *options)
    for number in (1, 2):
        shell.send("touch /workspace/done-{}\r".format(number))
        done = workspace / "done-{}".format(number)
        wait_until(done.exists, "command {} to run".format(number))
        wait_until(lambda n=number: shell.text.count(WARNING) >= n, "the warning to appear")


@pytest.mark.parametrize("network", ["none", "pasta"])
def test_shell_downloads_nothing(real, image, network):
    """The shell works offline and, if there is a connection, downloads nothing (R27).

    Case: Powerlevel10k downloads gitstatusd on opening and the shell keeps waiting.
    Affects: resources/shell
    How: container without network, where the shell must open without errors, and with it,
        where gitstatusd must not appear in any directory.
    """
    workspace = real.create("lab-one")
    shell = real.bare_shell(image["Id"], workspace, "--network", network)
    found = "/workspace/found"
    assert shell.run("find / -xdev -name 'gitstatusd*' -type f > {}".format(found)) == 0
    assert (workspace / "found").read_text(encoding="utf-8") == ""
    for problem in ("command not found", "curl:", "ERROR"):
        assert problem not in shell.text


def test_stop_from_another_terminal_is_explained(real):
    """When the engagement is stopped from another terminal, the open shell says what happened.

    Case: the shell disappears without explanation, or with a Podman error.
    Affects: core.engagements.open_shell, cli.shell
    How: `hdock stop` with a shell open.
    """
    workspace = real.create("lab-one")
    shell = real.shell("lab-one")
    shell.run("true")
    assert real.run("stop", "lab-one").returncode == 0
    assert shell.wait() == 0
    assert "was cut off" in shell.text
    assert sorted(read_actions(workspace)[-2:]) == ["shell_close", "stop"]


def test_closing_the_window_leaves_no_processes(real):
    """On closing the window nothing is left running, and the log shows it was cut off.

    Case: a scan goes on against the client without anyone seeing it.
    Affects: core.podman.open_shell
    How: the terminal is hung up with a long program running.
    """
    workspace = real.create("lab-one")
    shell = real.shell("lab-one")
    shell.send("sleep 32.72\r")
    wait_until(lambda: is_running("sleep", "32.72"), "sleep to start")
    shell.hang_up()
    wait_until(lambda: not is_running("sleep", "32.72"), "sleep to finish")
    wait_until(
        lambda: "zsh" not in podman("top", PREFIX + "lab-one", "args").stdout, "zsh to finish"
    )
    assert read_actions(workspace)[-1] == "shell_open"
    assert read_commands(workspace)[-1]["cmd"] == "sleep 32.72"


def test_logs_deleted_inside_are_created_again(real):
    """After deleting the logs from inside, the user is told, and commands are logged again.

    Case: the new directories cannot be written from the container, and nothing else is logged.
    Affects: core.journal.restore, core.engagements.open_shell, resources/shell/logging.zsh
    How: `rm -rf` in a shell that is then closed; another shell, once the scope is recorded.
    """
    workspace = real.create("lab-one")
    shell = real.shell("lab-one")
    shell.run("true")
    shell.send("rm -rf /workspace/logs\r")
    wait_until(lambda: not (workspace / "logs").exists(), "the logs to be deleted")
    shell.send("exit\r")
    assert shell.wait() == 0
    assert "part of the logs was missing" in shell.text
    assert read_actions(workspace) == ["logs_restored", "shell_close"]
    assert real.run("scope", "lab-one", "--reason", "The logs were deleted").returncode == 0
    assert real.shell("lab-one").run("true") == 0


def test_podman_keys_do_not_close_the_shell(real):
    """Ctrl+P and Ctrl+Q reach zsh.

    Case: when looking for the previous command, Podman detaches the session and leaves it open.
    Affects: core.podman.open_shell
    How: both keys in a row and another command afterwards.
    """
    real.create("lab-one")
    shell = real.shell("lab-one")
    shell.run("true")
    for key in ("\x10", "\x11", "\x15"):
        shell.send(key)
        # In a single read, Podman would not recognize them and the test would prove nothing.
        time.sleep(0.3)
    assert shell.run("false") == 1


def test_scope_changes_in_a_real_terminal(real, tmp_path):
    """A change by hand is explained on starting, and another one is made in an editor.

    Case: the editor does not get the terminal, or the question is not seen.
    Affects: cli.scope, cli.start, core.host.open_editor
    How: a line added by hand and `start` in a terminal; then `--edit` with a script that uses
        the terminal and adds another line.
    """
    workspace = real.create("lab-one")
    file = workspace / "scope.yaml"
    assert real.run("start", "lab-one").returncode == 0
    with file.open("a", encoding="utf-8") as scope:
        scope.write("# By hand\n")
    start = real.terminal("start", "lab-one")
    start.expect("What is the reason")
    assert "+# By hand" in start.text
    start.send("Agreed\r")
    assert start.wait() == 0

    editor = tmp_path / "my editor"
    editor.write_text('#!/bin/sh\nread -r line </dev/tty && echo "$line" >>"$1"\n')
    editor.chmod(0o700)
    # The real one: Podman uses it too.
    runtime = Path(real.env["XDG_RUNTIME_DIR"])
    before = set(runtime.glob("hdock-scope-*"))
    real.env["EDITOR"] = "'{}'".format(editor)
    real.env.pop("VISUAL", None)
    edition = real.terminal("scope", "lab-one", "--edit", "--reason", "More")
    edition.send("# In the editor\r")
    edition.expect("Save it?")
    edition.send("y\r")
    assert edition.wait() == 0
    assert file.read_text(encoding="utf-8").endswith("# By hand\n# In the editor\n")
    assert read_actions(workspace) == ["create", "scope", "start", "scope", "scope"]
    assert set(runtime.glob("hdock-scope-*")) <= before
