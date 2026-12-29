"""The tool's paths and the user's configuration."""

import getpass
import os
import re
import shlex
import tomllib
from dataclasses import dataclass
from pathlib import Path

from hdock.constants import APP_NAME
from hdock.core.errors import HdockError, UsageError

_ID_PATTERN = re.compile(r"[a-z0-9][a-z0-9-]{1,38}[a-z0-9]")
_CONFIG_KEYS = ("workspaces_dir", "shared_dir", "archive_dir", "operator", "file_manager")
# user-dirs.dirs only allows absolute paths or paths relative to $HOME.
_DOWNLOADS = re.compile(r'^XDG_DOWNLOAD_DIR="(\$HOME/|/)(.*)"$', re.MULTILINE)


@dataclass(frozen=True)
class Settings:
    workspaces_dir: Path
    shared_dir: Path
    archive_dir: Path | None = None
    operator: str | None = None
    # The program and its options. By default, the one the desktop has chosen.
    file_manager: tuple[str, ...] = ("xdg-open",)


def is_valid_engagement_id(engagement_id: str) -> bool:
    """Whether the id works as a directory, a hostname and a container name."""
    return _ID_PATTERN.fullmatch(engagement_id) is not None


def validate_engagement_id(engagement_id: str) -> None:
    """Raises `UsageError` if the id is not valid."""
    if not is_valid_engagement_id(engagement_id):
        raise UsageError(
            "Invalid identifier: {!r}. Use 3 to 40 characters: unaccented lowercase letters, "
            "digits and hyphens, with no hyphen at the start or the end.".format(engagement_id)
        )


def config_file() -> Path:
    return _xdg_dir("XDG_CONFIG_HOME", ".config") / APP_NAME / "config.toml"


def load_settings() -> Settings:
    """Reads `config.toml`. If it, or one of its keys, is missing, uses the default paths."""
    data_dir = _data_dir()
    values = {"workspaces_dir": data_dir / "workspaces", "shared_dir": data_dir / "shared"}
    file = config_file()
    for key, value in _read_config(file).items():
        if key == "operator":
            values[key] = _parse_operator(file, value)
        elif key == "file_manager":
            values[key] = _parse_command(file, key, value)
        else:
            values[key] = _parse_dir(file, key, value)
    return Settings(**values)


def operator() -> str:
    """Who works, for the logs: the one in `config.toml`, or the system's user name."""
    configured = load_settings().operator
    if configured is not None:
        return configured
    try:
        return getpass.getuser()
    # The user has no name in the system.
    except (OSError, KeyError):
        return str(os.getuid())


def runtime_dir() -> Path:
    """The user's private directory in memory. Raises `HdockError` if there is none."""
    value = Path(os.environ.get("XDG_RUNTIME_DIR", ""))
    if not value.is_absolute() or not value.is_dir():
        raise HdockError(
            "Editing needs a private directory in memory, and $XDG_RUNTIME_DIR does not "
            "say where it is. Log in normally, without su or sudo, or edit the file by hand."
        )
    return value


def archive_dir() -> Path | None:
    """Directory for archives: the one in `config.toml`, or Downloads. None if unknown."""
    configured = load_settings().archive_dir
    if configured is not None:
        return configured
    try:
        content = (_xdg_dir("XDG_CONFIG_HOME", ".config") / "user-dirs.dirs").read_text(
            encoding="utf-8", errors="replace"
        )
    except OSError:
        return None
    match = _DOWNLOADS.search(content)
    # With no name it is the home directory itself: that is how Downloads is disabled.
    if match is None or not match[2]:
        return None
    if match[1] == "/":
        return Path("/" + match[2])
    return Path.home() / match[2]


def workspaces_log() -> Path:
    """Log of archived and deleted workspaces."""
    return _data_dir() / "workspaces.log"


def workspace_dir(engagement_id: str) -> Path:
    """Directory of an engagement, whether or not it exists. Always validates the id."""
    validate_engagement_id(engagement_id)
    return load_settings().workspaces_dir / engagement_id


def user_file(path: Path) -> Path:
    """A file given by the user, who can use `~` and links, unlike the container."""
    try:
        return path.expanduser().resolve()
    except (RuntimeError, OSError) as error:
        raise HdockError("Cannot use the path {}: {}".format(path, error)) from error


def is_file(path: Path) -> bool:
    """Like the method of `Path`, which fails if the name is too long or has no permission."""
    try:
        return path.is_file()
    except OSError:
        return False


def ensure_base_dirs() -> None:
    """Creates any missing base directories. Does not change permissions of existing ones."""
    settings = load_settings()
    for directory in (settings.workspaces_dir, settings.shared_dir):
        make_private_dir(directory)


def make_private_dir(directory: Path) -> None:
    """Creates a directory only the user can access. Leaves the permissions of an existing one."""
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError as error:
        raise HdockError(
            "Cannot create the directory {}: {}".format(directory, error.strerror)
        ) from error


def is_exposed(path: Path) -> bool:
    """Whether it exists and grants any permission to the group or to other users."""
    try:
        return path.stat().st_mode & 0o077 != 0
    except FileNotFoundError:
        return False
    except OSError as error:
        raise HdockError("Cannot check {}: {}".format(path, error.strerror)) from error


def set_mode(path: Path, mode: int) -> None:
    """Changes the permissions of that path, not those of its contents."""
    try:
        path.chmod(mode)
    except OSError as error:
        raise HdockError(
            "Cannot change the permissions of {}: {}".format(path, error.strerror)
        ) from error


def _data_dir() -> Path:
    return _xdg_dir("XDG_DATA_HOME", ".local/share") / APP_NAME


def _xdg_dir(variable: str, default: str) -> Path:
    # The XDG specification says to ignore empty or relative values.
    value = Path(os.environ.get(variable, ""))
    if value.is_absolute():
        return value
    return Path.home() / default


def _read_config(file: Path) -> dict[str, object]:
    try:
        content = file.read_bytes()
    except FileNotFoundError:
        return {}
    except OSError as error:
        raise HdockError("Cannot read {}: {}".format(file, error.strerror)) from error

    try:
        config = tomllib.loads(content.decode("utf-8"))
    except ValueError as error:
        raise HdockError("{} is not valid TOML: {}".format(file, error)) from error

    for key in config:
        if key not in _CONFIG_KEYS:
            raise HdockError(
                "Unknown key in {}: {}. The accepted keys are: {}".format(
                    file, key, ", ".join(_CONFIG_KEYS)
                )
            )
    return config


def _parse_operator(file: Path, value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise HdockError("In {}, operator must be a name in quotes.".format(file))
    return value.strip()


def _parse_command(file: Path, key: str, value: object) -> tuple[str, ...]:
    """A program with its options, written as in the shell."""
    args = []
    if isinstance(value, str):
        try:
            args = shlex.split(value)
        except ValueError as error:
            raise HdockError(
                "In {}, {} is not well written: {}".format(file, key, value)
            ) from error
    if not args or not args[0]:
        raise HdockError("In {}, {} must be a program in quotes.".format(file, key))
    return tuple(args)


def _parse_dir(file: Path, key: str, value: object) -> Path:
    if not isinstance(value, str):
        raise HdockError("In {}, {} must be a string with a path.".format(file, key))
    try:
        directory = Path(value).expanduser()
    except RuntimeError as error:
        raise HdockError(
            "In {}, the user in the path of {} does not exist: {}".format(file, key, value)
        ) from error
    if not directory.is_absolute():
        raise HdockError(
            "In {}, {} must be an absolute path or start with ~: {!r}".format(file, key, value)
        )
    return directory
