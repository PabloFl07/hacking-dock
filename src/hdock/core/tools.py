"""Reads and validates the tool list of each mode."""

import re
import tomllib
from importlib import resources
from importlib.resources.abc import Traversable
from typing import Any

from hdock.core.errors import HdockError, UsageError

_BASE = "base"
_SUFFIX = ".toml"
_PACKAGE_PATTERN = re.compile(r"[a-z0-9][a-z0-9+.-]+")
_FILE_KEYS = {"description", "tool"}
_TOOL_KEYS = {"name", "source"}


def available_modes() -> list[str]:
    """Modes that can be requested. `base` is not one: it is always included."""
    modes = []
    for file in _tools_dir().iterdir():
        name = file.name.removesuffix(_SUFFIX)
        if file.name.endswith(_SUFFIX) and name != _BASE:
            modes.append(name)
    return sorted(modes)


def normalize_modes(modes: list[str]) -> list[str]:
    """Modes sorted and without duplicates. Raises `UsageError` if any does not exist."""
    available = available_modes()
    if not modes:
        raise UsageError("Specify at least one mode. Available: {}".format(", ".join(available)))
    for mode in modes:
        if mode not in available:
            raise UsageError("Invalid mode: {!r}. Available: {}".format(mode, ", ".join(available)))
    return sorted(set(modes))


def resolve_packages(modes: list[str]) -> list[str]:
    """Packages of `base` and of the modes, sorted and without duplicates."""
    packages = set()
    for name in [_BASE, *normalize_modes(modes)]:
        packages.update(_read_packages(_tools_dir() / (name + _SUFFIX)))
    return sorted(packages)


def _tools_dir() -> Traversable:
    return resources.files("hdock") / "resources" / "tools"


def _read_packages(file: Traversable) -> list[str]:
    try:
        content = tomllib.loads(file.read_bytes().decode("utf-8"))
    except ValueError as error:
        raise HdockError("{} is not valid TOML: {}".format(file.name, error)) from error

    _reject_unknown_keys(content, _FILE_KEYS, file.name)
    if not isinstance(content.get("description"), str):
        raise HdockError("In {}, description is missing or is not a string.".format(file.name))
    tools = content.get("tool")
    if not isinstance(tools, list) or not tools:
        raise HdockError("In {} there is no [[tool]] entry.".format(file.name))
    return [_read_package(tool, file.name) for tool in tools]


def _read_package(tool: Any, file_name: str) -> str:
    if not isinstance(tool, dict):
        raise HdockError("In {}, each tool must be a [[tool]] entry.".format(file_name))
    name = tool.get("name")
    if not isinstance(name, str) or _PACKAGE_PATTERN.fullmatch(name) is None:
        raise HdockError("In {}, invalid package name: {!r}".format(file_name, name))
    _reject_unknown_keys(tool, _TOOL_KEYS, "{}, tool {}".format(file_name, name))
    source = tool.get("source")
    if source != "apt":
        raise HdockError(
            "In {}, tool {} uses the source {!r}. Only 'apt' is supported.".format(
                file_name, name, source
            )
        )
    return name


def _reject_unknown_keys(table: dict[str, Any], allowed: set[str], where: str) -> None:
    unknown = sorted(set(table) - allowed)
    if unknown:
        raise HdockError("Unknown key in {}: {}".format(where, ", ".join(unknown)))
