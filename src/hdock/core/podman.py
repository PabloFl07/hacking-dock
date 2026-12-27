"""Translates operations into Podman commands and interprets its answers."""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hdock import constants
from hdock.core import process
from hdock.core.errors import PodmanError

# Codes `podman exec` uses to say that it could not run the program.
_EXEC_FAILURES = frozenset({125, 126, 127})


@dataclass(frozen=True)
class Mount:
    """Host directory visible in the container. The path cannot contain commas."""

    source: Path
    target: str
    read_only: bool = False


def run(args: list[str]) -> str:
    """Runs `podman` with those arguments and returns its output."""
    return _output(args, process.run(["podman", *args]))


def run_json(args: list[str]) -> Any:
    """Like `run`, for commands that answer in JSON."""
    output = run(args)
    try:
        return json.loads(output)
    except json.JSONDecodeError as error:
        raise _unexpected(args, output) from error


def version() -> tuple[int, int, int]:
    """Podman's version, without suffixes such as `-rc1`."""
    args = ["version", "--format", "{{.Client.Version}}"]
    output = run(args)
    match = re.match(r"(\d+)\.(\d+)\.(\d+)", output.strip())
    if match is None:
        raise _unexpected(args, output)
    return int(match[1]), int(match[2]), int(match[3])


def storage_dir() -> Path:
    """Directory where Podman stores its images. It may not exist yet."""
    args = ["info", "--format", "{{.Store.GraphRoot}}"]
    output = run(args)
    directory = Path(output.strip())
    if not directory.is_absolute():
        raise _unexpected(args, output)
    return directory


def migrate() -> None:
    """Applies the new subuid and subgid ranges. Stops the running containers."""
    run(["system", "migrate"])


def pull(image: str, on_line: Callable[[str], None]) -> None:
    """Downloads an image, even if there is already a local copy."""
    _stream(["pull", image], on_line)


def image_digest(image: str) -> str:
    """Digest that can be used to request an already downloaded image again."""
    args = ["image", "inspect", "--format", "{{.Digest}}", image]
    output = run(args)
    digest = output.strip()
    if re.fullmatch(r"sha256:[0-9a-f]{64}", digest) is None:
        raise _unexpected(args, output)
    return digest


def build(
    context: Path,
    id_file: Path,
    build_args: dict[str, str],
    labels: dict[str, str],
    use_cache: bool,
    on_line: Callable[[str], None],
) -> str:
    """Builds an untagged image and returns its ID."""
    args = ["build", "--iidfile", str(id_file)]
    if not use_cache:
        args.append("--no-cache")
    for name, value in build_args.items():
        args.extend(["--build-arg", name + "=" + value])
    for name, value in labels.items():
        args.extend(["--label", name + "=" + value])
    args.append(str(context))
    _stream(args, on_line)
    try:
        return id_file.read_text(encoding="utf-8").strip()
    except OSError as error:
        raise PodmanError("Podman did not report the ID of the image it built.") from error


def tag(image_id: str, name: str) -> None:
    run(["tag", image_id, name])


def list_images() -> list[dict[str, Any]]:
    """All local images, without the intermediate layers."""
    return run_json(["images", "--format", "json"])


def create_container(
    image_id: str,
    name: str,
    hostname: str,
    network: str,
    mounts: list[Mount],
    environment: dict[str, str],
    labels: dict[str, str],
    id_file: Path,
) -> None:
    """Creates a stopped container. Podman writes its ID to `id_file` if it gets to create it."""
    args = ["create", "--cidfile", str(id_file), "--name", name, "--hostname", hostname]
    args.extend(["--pull=never", "--network", network, "--init", "--tz=local"])
    # Podman would copy the host's proxy variables, and traffic would silently go through it.
    args.append("--http-proxy=false")
    for mount in mounts:
        value = "type=bind,source={},target={}".format(mount.source, mount.target)
        if mount.read_only:
            value += ",readonly"
        args.extend(["--mount", value])
    for key, value in environment.items():
        args.extend(["--env", key + "=" + value])
    for key, value in labels.items():
        args.extend(["--label", key + "=" + value])
    args.append(image_id)
    # Interrupting it halfway could leave a container without its ID written down.
    _output(args, process.run_to_end(["podman", *args]))


def list_containers(label: str | None = None) -> list[dict[str, Any]]:
    """All containers, running or not. With `label`, only those that have it."""
    args = ["ps", "--all", "--format", "json"]
    if label is not None:
        args.extend(["--filter", "label=" + label])
    return run_json(args)


def mount_source(container_id: str, target: str) -> Path | None:
    """Host directory mounted at `target`."""
    args = ["container", "inspect", container_id]
    try:
        for mount in run_json(args)[0]["Mounts"]:
            if mount["Destination"] == target:
                return Path(mount["Source"])
    except (KeyError, IndexError, TypeError) as error:
        raise PodmanError("Podman does not report the mounts of {}".format(container_id)) from error
    return None


def start_container(container_id: str) -> None:
    run(["start", container_id])


def stop_container(container_id: str) -> None:
    run(["stop", container_id])


def remove_container(container_id: str) -> None:
    """Stops the container if needed and deletes it."""
    run(["rm", "--force", container_id])


def knows_terminal(container_id: str, terminal: str) -> bool:
    """Whether the container knows that `TERM`. Raises `PodmanError` if it cannot be entered."""
    args = ["exec", container_id, "infocmp", "--", terminal]
    result = process.run(["podman", *args])
    if result.exit_code in _EXEC_FAILURES:
        _output(args, result)
    return result.exit_code == 0


def open_shell(container_id: str, environment: dict[str, str]) -> None:
    """Opens zsh in the user's terminal and waits for it to finish.

    Does not interpret the exit code: it is usually that of the last command in the shell.
    """
    args = ["exec", "--interactive", "--tty", "--workdir", constants.WORKSPACE_TARGET]
    # Podman grabs Ctrl+P and Ctrl+Q to detach, which would leave zsh alive in the container.
    args.append("--detach-keys=")
    for key, value in environment.items():
        args.extend(["--env", key + "=" + value])
    args.extend([container_id, "zsh"])
    process.interactive(["podman", *args])


def label(name: str) -> str:
    """Full name of one of hdock's labels."""
    return constants.LABEL_PREFIX + "." + name


def names(entry: dict[str, Any]) -> list[str]:
    """The names of an entry of `list_images` or `list_containers`."""
    # Podman omits the key for untagged images.
    return entry.get("Names") or []


def _output(args: list[str], result: process.Result) -> str:
    if result.exit_code != 0:
        raise PodmanError(
            "Podman failed with code {} when running: podman {}\n{}".format(
                result.exit_code, " ".join(args), result.stderr.strip()
            )
        )
    return result.stdout


def _stream(args: list[str], on_line: Callable[[str], None]) -> None:
    exit_code = process.stream(["podman", *args], on_line)
    if exit_code != 0:
        raise PodmanError(
            "podman {} failed with code {}. The reason is in the output above.".format(
                args[0], exit_code
            )
        )


def _unexpected(args: list[str], output: str) -> PodmanError:
    return PodmanError(
        "Unexpected answer from Podman when running: podman {}\n{}".format(
            " ".join(args), output.strip()
        )
    )
