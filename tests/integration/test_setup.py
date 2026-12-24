import os
import pwd
import shutil
import stat
from types import SimpleNamespace

import pytest

from hdock.core import host, paths
from hdock.core.process import Result

USER = pwd.getpwuid(os.getuid()).pw_name
ENOUGH = "{}:100000:65536\n".format(USER)


@pytest.fixture
def machine(podman, isolated_home, monkeypatch):
    """Machine ready except for hdock's directories. Other programs are simulated."""
    state = SimpleNamespace(
        installed={"podman", "passt", "newuidmap", "pacman", "fc-list"},
        free=50 * 10**9,
        fonts="MesloLGS NF\n",
        user_id=1000,
        home=isolated_home,
        podman=podman,
    )
    host.SUBUID_FILE.write_text(ENOUGH, encoding="utf-8")
    host.SUBGID_FILE.write_text(ENOUGH, encoding="utf-8")
    podman.programs["fc-list"] = lambda args: Result(0, state.fonts, "")

    def which(name):
        if name in state.installed:
            return "/usr/bin/" + name
        return None

    monkeypatch.setattr(shutil, "which", which)
    monkeypatch.setattr(shutil, "disk_usage", lambda path: SimpleNamespace(free=state.free))
    monkeypatch.setattr(os, "geteuid", lambda: state.user_id)
    return state


def sudo_calls(machine):
    return [args for args in machine.podman.other_calls if args[0] == "sudo"]


def mode(path):
    return stat.S_IMODE(path.stat().st_mode)


def test_second_run_has_nothing_to_do(cli, machine, workspaces):
    """After applying the fixes, running `setup` again offers nothing (R1).

    Case: a fix does not solve what is checked and `setup` keeps offering it.
    Affects: core.host, cli.setup
    How: first run without directories and accepting; the second has no answers.
    """
    first = cli("setup", answers="y\n", terminal=True)
    second = cli("setup", terminal=True)
    assert (first.code, second.code) == (0, 0)
    assert mode(workspaces) == 0o700
    assert "[y/N]" in first.err
    assert "[y/N]" not in second.err


def test_check_changes_nothing(cli, machine, workspaces, snapshot):
    """`setup --check` shows the commands without running them or asking (R2).

    Case: the user only wanted to look, and gets permissions changed or a password prompt.
    Affects: core.host.check, cli.setup
    How: a directory and the subuid range are missing, and another directory is open to all.
    """
    workspaces.mkdir(parents=True)
    workspaces.chmod(0o755)
    host.SUBUID_FILE.write_text("", encoding="utf-8")
    before = snapshot(machine.home)
    result = cli("setup", "--check", answers="y\ny\ny\n", terminal=True)
    assert result.code == 3
    for command in ("mkdir", "chmod 700", "usermod"):
        assert command in result.out
    assert "[y/N]" not in result.err
    assert snapshot(machine.home) == before
    assert sudo_calls(machine) == []


@pytest.mark.parametrize(("essential", "code"), [(True, 3), (False, 0)])
def test_rejected_fix_is_not_applied(cli, machine, workspaces, essential, code):
    """A rejected fix is not run or repeated, and the code says whether it was serious (R3).

    Case: the system is changed after a "no", or `setup` approves a machine that will not work.
    Affects: core.host.next_fix, core.host.is_ready, cli.setup
    How: every fix is rejected, with the subuid range and without it.
    """
    if essential:
        host.SUBUID_FILE.write_text("", encoding="utf-8")
    result = cli("setup", answers="n\n" * 5, terminal=True)
    assert result.code == code
    assert result.err.count("[y/N]") == 1 + essential
    assert not workspaces.exists()
    assert sudo_calls(machine) == []


@pytest.mark.parametrize("exit_code", [0, 1])
def test_useless_fix_stops_setup(cli, machine, exit_code):
    """If a fix fails or does not solve the problem, `setup` stops.

    Case: the same fix is offered endlessly, or it is said to have gone well.
    Affects: core.host.apply, cli.setup
    How: simulated sudo that changes nothing and exits with 0 or 1.
    """
    host.SUBUID_FILE.write_text("", encoding="utf-8")
    machine.podman.programs["sudo"] = lambda args: Result(exit_code, "", "")
    result = cli("setup", answers="y\n" * 5, terminal=True)
    assert result.code == 3
    assert len(sudo_calls(machine)) == 1
    # Running containers are only stopped if the range was added.
    assert ("system migrate" in machine.podman.commands()) == (exit_code == 0)


def test_missing_programs_are_installed_and_checked(cli, machine):
    """After installing what is missing, what depended on it is checked.

    Case: a Podman that is too old gets installed and `setup` says all is well.
    Affects: core.host.check, core.host.apply
    How: without podman or newuidmap; simulated pacman installs Podman 4.9.
    """
    machine.installed -= {"podman", "newuidmap"}
    machine.podman.podman_version = "4.9.3"

    def install(args):
        machine.installed |= {"podman", "newuidmap"}
        return Result(0, "", "")

    machine.podman.programs["sudo"] = install
    result = cli("setup", answers="y\nn\n", terminal=True)
    assert sudo_calls(machine) == [["sudo", "pacman", "-S", "--needed", "podman", "shadow"]]
    assert "4.9.3" in result.out
    assert result.code == 3


def test_fixes_are_not_applied_without_a_terminal(cli, machine, workspaces):
    """Without a terminal to confirm in, `setup` changes nothing.

    Case: `yes | hdock setup` or a scheduled task modify the system.
    Affects: cli.setup
    How: the directories are missing and the answers arrive through a pipe.
    """
    result = cli("setup", answers="y\ny\n", terminal=False)
    assert result.code == 2
    assert not workspaces.exists()


def test_only_exposed_items_are_closed(cli, machine, isolated_home):
    """The configured directories and config.toml are closed, not what they contain.

    Case: data is left visible because the wrong directory was checked, or the permissions
        of the evidence are changed.
    Affects: core.host, core.paths.set_mode
    How: config.toml with another workspaces directory, open to all, and config.toml open
        only to the group; inside the directory there is a file.
    """
    config = paths.config_file()
    config.parent.mkdir(parents=True)
    config.write_text('workspaces_dir = "~/other"\n', encoding="utf-8")
    config.chmod(0o640)
    evidence = isolated_home / "other/evidence.txt"
    evidence.parent.mkdir()
    evidence.parent.chmod(0o755)
    evidence.touch()
    evidence.chmod(0o644)
    assert cli("setup", answers="y\ny\n", terminal=True).code == 0
    assert (mode(evidence.parent), mode(evidence), mode(config)) == (0o700, 0o644, 0o600)


def test_warnings_do_not_block(cli, machine):
    """With little space or no Nerd Font there is a warning, but the machine will do.

    Case: the build fills the disk without warning, or `setup` refuses because of a font.
    Affects: core.host.check
    How: 5 GB free and only regular fonts, refusing to create the directories.
    """
    machine.free = 5 * 10**9
    machine.fonts = "DejaVu Sans\nNoto Sans\n"
    result = cli("setup", "--check")
    assert result.code == 0
    assert "3 warnings" in result.out


def test_root_is_rejected_at_once(cli, machine):
    """As root, `setup` refuses before doing anything.

    Case: `sudo hdock setup` prepares the root user and not the user's own.
    Affects: core.host.check
    How: effective uid 0.
    """
    machine.user_id = 0
    assert cli("setup", terminal=True).code == 3
    assert machine.podman.calls == []
