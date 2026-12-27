"""The host: the checks and fixes that `setup` offers, and the user's own programs."""

import os
import pwd
import re
import shlex
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from functools import partial
from pathlib import Path

from hdock.constants import APP_NAME, MIN_FREE_SPACE, MIN_PODMAN_VERSION, MIN_SUBORDINATE_IDS
from hdock.core import paths, podman, process
from hdock.core.errors import HdockError, HostError

# Required program and the Arch package that provides it.
_PROGRAMS = {"podman": "podman", "passt": "passt", "newuidmap": "shadow"}

SUBUID_FILE = Path("/etc/subuid")
SUBGID_FILE = Path("/etc/subgid")
_FIRST_SUBORDINATE_ID = 100_000
# 2^32 - 1 is not a valid id: the kernel uses it to mean "none".
_LAST_ID = 2**32 - 2

# Patched fonts end in "Nerd Font" or in its short form, as in "MesloLGS NF".
_NERD_FONT = re.compile(r"Nerd Font|\bNF[MP]?\b")


def open_editor(file: Path) -> None:
    """Opens the user's editor and waits. Raises `HdockError` if it does not end well."""
    variable = "VISUAL"
    command = os.environ.get(variable, "").strip()
    if not command:
        variable = "EDITOR"
        command = os.environ.get(variable, "").strip()
    if not command:
        raise HdockError(
            "There is no editor to open. Choose one, for example with: export EDITOR=nano"
        )
    try:
        args = shlex.split(command)
    except ValueError as error:
        raise HdockError("${} is not well written: {}".format(variable, command)) from error
    try:
        exit_code = process.interactive([*args, str(file)])
    except HostError as error:
        raise HdockError("Cannot run {}, the editor in ${}".format(args[0], variable)) from error
    if exit_code != 0:
        raise HdockError(
            "The editor ended with an error, code {}. Nothing was saved.".format(exit_code)
        )


def open_folder(folder: Path) -> None:
    """Opens it in the user's file manager, without waiting for the user to close it.

    Raises `HdockError` if it fails at once. A later failure is not seen.
    """
    args = paths.load_settings().file_manager
    advice = "Choose another one with file_manager, in {}. The folder is: {}".format(
        paths.config_file(), folder
    )
    try:
        exit_code = process.launch([*args, str(folder)])
    except HostError as error:
        raise HdockError("Cannot run {}, the file manager. {}".format(args[0], advice)) from error
    if exit_code not in (None, 0):
        raise HdockError(
            "The file manager, {}, ended with an error, code {}. {}".format(
                args[0], exit_code, advice
            )
        )


class Status(StrEnum):
    OK = "ok"
    # Something essential is missing.
    MISSING = "missing"
    # Worth fixing, but you can work without it.
    WARNING = "warning"
    # Depends on something that is missing.
    UNKNOWN = "not checked"


@dataclass(frozen=True)
class Step:
    """A change to the host. `command` is what the user is shown."""

    command: str
    run: Callable[[], None] = field(compare=False, repr=False)


@dataclass(frozen=True)
class Fix:
    """Fix for the check `check`. It is confirmed as a whole, with all its steps."""

    check: str
    steps: tuple[Step, ...]
    warning: str | None = None


@dataclass(frozen=True)
class CheckResult:
    name: str
    status: Status
    message: str
    fix: Fix | None = None


@dataclass(frozen=True)
class _Range:
    owner: str
    first: int
    count: int


def check() -> list[CheckResult]:
    """Checks the host without changing anything."""
    if os.geteuid() == 0:
        raise HostError(
            "{} must not be run as root. Run the command again as your user, without sudo.".format(
                APP_NAME
            )
        )
    settings = paths.load_settings()
    missing = [name for name in _PROGRAMS if shutil.which(name) is None]
    has_podman = "podman" not in missing
    return [
        _check_programs(missing),
        _check_version(has_podman),
        _check_subordinate_ids(not missing),
        _check_dirs(settings),
        _check_permissions(settings),
        _check_space(has_podman),
        _check_font(),
    ]


def is_ready(results: list[CheckResult]) -> bool:
    """Whether nothing essential is missing."""
    return all(result.status != Status.MISSING for result in results)


def next_fix(results: list[CheckResult], rejected: set[str]) -> Fix | None:
    """First fix still to be offered. `rejected` holds the checks that were turned down."""
    for result in results:
        if result.fix is not None and result.name not in rejected:
            return result.fix
    return None


def apply(fix: Fix) -> list[CheckResult]:
    """Applies a fix the user has already confirmed, and checks the host again.

    Raises `HostError` if a step fails or if the problem is still there afterwards.
    """
    for step in fix.steps:
        try:
            step.run()
        except HdockError as error:
            raise HostError("The fix failed: {}\n{}".format(step.command, error)) from error
    results = check()
    for result in results:
        if result.name == fix.check and result.status != Status.OK:
            raise HostError(
                "The fix finished, but the problem is still there. {}: {}".format(
                    result.name, result.message
                )
            )
    return results


def _check_programs(missing: list[str]) -> CheckResult:
    name = "Programs"
    if not missing:
        return CheckResult(name, Status.OK, ", ".join(_PROGRAMS))
    message = "not found: " + ", ".join(missing)
    if shutil.which("pacman") is None:
        return CheckResult(name, Status.MISSING, message + ". Install with your package manager")
    packages = [_PROGRAMS[program] for program in missing]
    step = _command(["sudo", "pacman", "-S", "--needed", *packages])
    return CheckResult(name, Status.MISSING, message, Fix(name, (step,)))


def _check_version(has_podman: bool) -> CheckResult:
    name = "Podman version"
    if not has_podman:
        return CheckResult(name, Status.UNKNOWN, "podman is missing")
    try:
        version = podman.version()
    except HdockError as error:
        return CheckResult(name, Status.MISSING, "cannot be checked. " + str(error))
    text = _version_text(version)
    if version < MIN_PODMAN_VERSION:
        needed = _version_text(MIN_PODMAN_VERSION)
        message = "{}. Update it to {} or later".format(text, needed)
        return CheckResult(name, Status.MISSING, message)
    return CheckResult(name, Status.OK, text)


def _check_subordinate_ids(has_programs: bool) -> CheckResult:
    name = "subuid and subgid ranges"
    uid = os.getuid()
    user = pwd.getpwuid(uid).pw_name
    ranges = {file: _read_ranges(file) for file in (SUBUID_FILE, SUBGID_FILE)}
    short = []
    for file, entries in ranges.items():
        total = sum(entry.count for entry in entries if entry.owner in (user, str(uid)))
        if total < MIN_SUBORDINATE_IDS:
            short.append(file)
    if not short:
        return CheckResult(name, Status.OK, "large enough for {}".format(user))

    message = "{} does not have {} ids in: {}".format(
        user, MIN_SUBORDINATE_IDS, ", ".join(str(file) for file in short)
    )
    if not has_programs:
        # The fix ends with `podman system migrate`, which needs them.
        message += ". The fix will be offered once the programs are installed"
        return CheckResult(name, Status.MISSING, message)
    first = _free_range([entry for entries in ranges.values() for entry in entries])
    if first is None:
        message += ". There is no room for another range after the existing ones"
        return CheckResult(name, Status.MISSING, message)
    fix = Fix(
        name,
        _subordinate_id_steps(user, short, first),
        "podman system migrate stops the running containers.",
    )
    return CheckResult(name, Status.MISSING, message, fix)


def _subordinate_id_steps(user: str, files: list[Path], first: int) -> tuple[Step, ...]:
    steps = []
    # usermod refuses to add ranges if the file does not exist.
    absent = [str(file) for file in files if not file.exists()]
    if absent:
        steps.append(_command(["sudo", "touch", *absent]))
    args = ["sudo", "usermod"]
    new_range = "{}-{}".format(first, first + MIN_SUBORDINATE_IDS - 1)
    if SUBUID_FILE in files:
        args.extend(["--add-subuids", new_range])
    if SUBGID_FILE in files:
        args.extend(["--add-subgids", new_range])
    steps.append(_command([*args, user]))
    steps.append(Step("podman system migrate", podman.migrate))
    return tuple(steps)


def _read_ranges(file: Path) -> list[_Range]:
    """Ranges of all users. Ignores malformed lines."""
    try:
        content = file.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return []
    except OSError as error:
        raise HdockError("Cannot read {}: {}".format(file, error.strerror)) from error
    ranges = []
    for line in content.splitlines():
        match = re.fullmatch(r"([^:]+):([0-9]+):([0-9]+)", line.strip())
        if match is not None:
            ranges.append(_Range(match[1], int(match[2]), int(match[3])))
    return ranges


def _free_range(ranges: list[_Range]) -> int | None:
    """First id of a range placed after all the existing ones, or `None` if it does not fit."""
    first = max([_FIRST_SUBORDINATE_ID, *(entry.first + entry.count for entry in ranges)])
    if first + MIN_SUBORDINATE_IDS - 1 > _LAST_ID:
        return None
    return first


def _check_dirs(settings: paths.Settings) -> CheckResult:
    name = "Directories"
    wanted = (paths.config_file().parent, settings.workspaces_dir, settings.shared_dir)
    absent = [directory for directory in wanted if not directory.is_dir()]
    if not absent:
        return CheckResult(name, Status.OK, "created")
    steps = []
    for directory in absent:
        command = shlex.join(["mkdir", "-p", "-m", "700", str(directory)])
        steps.append(Step(command, partial(paths.make_private_dir, directory)))
    message = "not found: " + ", ".join(str(directory) for directory in absent)
    return CheckResult(name, Status.WARNING, message, Fix(name, tuple(steps)))


def _check_permissions(settings: paths.Settings) -> CheckResult:
    name = "Permissions"
    wanted = (
        (settings.workspaces_dir, 0o700),
        (settings.shared_dir, 0o700),
        (paths.config_file(), 0o600),
    )
    steps = []
    exposed = []
    for path, mode in wanted:
        if paths.is_exposed(path):
            exposed.append(str(path))
            command = shlex.join(["chmod", "{:o}".format(mode), str(path)])
            steps.append(Step(command, partial(paths.set_mode, path, mode)))
    if not exposed:
        return CheckResult(name, Status.OK, "only your user has access")
    message = "other users have permissions on: " + ", ".join(exposed)
    return CheckResult(name, Status.WARNING, message, Fix(name, tuple(steps)))


def _check_space(has_podman: bool) -> CheckResult:
    name = "Free space"
    if not has_podman:
        return CheckResult(name, Status.UNKNOWN, "podman is missing")
    try:
        directory = podman.storage_dir()
        # Podman does not create its directory until it needs it.
        while not directory.exists():
            directory = directory.parent
        free = shutil.disk_usage(directory).free
    except (HdockError, OSError) as error:
        return CheckResult(name, Status.UNKNOWN, str(error))
    message = "{:.1f} GB in {}".format(free / 10**9, directory)
    if free < MIN_FREE_SPACE:
        message += ". At least {:.0f} GB is recommended".format(MIN_FREE_SPACE / 10**9)
        return CheckResult(name, Status.WARNING, message)
    return CheckResult(name, Status.OK, message)


def _check_font() -> CheckResult:
    name = "Nerd Font"
    if shutil.which("fc-list") is None:
        return CheckResult(name, Status.UNKNOWN, "fc-list is missing")
    result = process.run(["fc-list", ":", "family"])
    if result.exit_code != 0:
        return CheckResult(name, Status.UNKNOWN, "fc-list failed: " + result.stderr.strip())
    if _NERD_FONT.search(result.stdout) is None:
        message = "none installed: the prompt will not show its icons properly"
        return CheckResult(name, Status.WARNING, message)
    return CheckResult(name, Status.OK, "installed")


def _command(args: list[str]) -> Step:
    return Step(shlex.join(args), partial(_run, args))


def _run(args: list[str]) -> None:
    exit_code = process.interactive(args)
    if exit_code != 0:
        raise HostError("It exited with code {}.".format(exit_code))


def _version_text(version: tuple[int, int, int]) -> str:
    return ".".join(str(number) for number in version)
