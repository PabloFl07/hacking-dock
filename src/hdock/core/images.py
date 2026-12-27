"""Builds hdock's images and finds them by their labels."""

import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from importlib import resources
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from hdock import constants
from hdock.core import clock, podman, tools
from hdock.core.errors import HdockError, PodmanError, UsageError

_ID_PATTERN = re.compile(r"[0-9a-f]{4,64}")
_DIGEST_PATTERN = re.compile(r"sha256:[0-9a-f]{64}")


@dataclass(frozen=True)
class Image:
    tag: str
    id: str
    modes: tuple[str, ...]
    base_digest: str
    built_at: datetime
    size: int

    @property
    def short_id(self) -> str:
        """The abbreviated ID, as Podman shows it."""
        return self.id.removeprefix("sha256:")[:12]


def build(
    modes: list[str],
    on_line: Callable[[str], None],
    base_digest: str | None = None,
    use_cache: bool = False,
    on_step: Callable[[str], None] | None = None,
) -> Image:
    """Builds an image and tags it only if the build succeeds.

    `on_step` receives the name of each step as it starts, and `on_line` the rest of the output.
    """
    if on_step is None:
        on_step = on_line

    def handle_line(line: str) -> None:
        if line.startswith(constants.STEP_MARKER):
            on_step(line.removeprefix(constants.STEP_MARKER))
        else:
            on_line(line)

    modes = tools.normalize_modes(modes)
    packages = tools.resolve_packages(modes)
    base_digest = _resolve_base(base_digest, on_line, on_step)
    built_at = clock.now().replace(microsecond=0)
    labels = {
        podman.label("managed"): "true",
        podman.label("modes"): ",".join(modes),
        podman.label("base-digest"): base_digest,
        podman.label("built-at"): built_at.isoformat(),
    }
    with TemporaryDirectory(prefix=constants.APP_NAME + "-build-") as directory:
        context = Path(directory) / "context"
        _prepare_context(context, packages)
        image_id = podman.build(
            context=context,
            id_file=Path(directory) / "image-id",
            build_args={"BASE_DIGEST": base_digest},
            labels=labels,
            use_cache=use_cache,
            on_line=handle_line,
        )
    return _tag(image_id, modes, built_at)


def _resolve_base(
    requested: str | None, on_line: Callable[[str], None], on_step: Callable[[str], None]
) -> str:
    """The digest of the Kali image to build on. Without one, that of today's, downloading it."""
    if requested is not None and _DIGEST_PATTERN.fullmatch(requested) is None:
        raise UsageError(
            "Invalid digest: {!r}. It must be sha256: followed by 64 lowercase "
            "hexadecimal digits.".format(requested)
        )
    on_step("Downloading Kali")
    if requested is not None:
        # The build itself does the download.
        return requested
    podman.pull(constants.BASE_IMAGE, on_line)
    return podman.image_digest(constants.BASE_IMAGE)


def find_latest(modes: list[str]) -> Image | None:
    """The newest image with exactly those modes."""
    wanted = tuple(tools.normalize_modes(modes))
    candidates = [image for image in _list() if image.modes == wanted]
    return max(candidates, key=lambda image: image.built_at, default=None)


def find_by_tag(tag: str) -> Image | None:
    """The image with that full tag, such as `hdock:light-2026.12.22`."""
    for image in _list():
        if image.tag == tag:
            return image
    return None


def is_available(image_id: str) -> bool:
    """Whether an image of hdock with that whole ID is still there, even without its tag."""
    for entry in podman.list_images():
        labels = entry.get("Labels") or {}
        if labels.get(podman.label("managed")) == "true" and _full_id(entry) == image_id:
            return True
    return False


def list_all() -> list[Image]:
    """hdock's tagged images, newest first."""
    return sorted(_list(), key=lambda image: image.built_at, reverse=True)


def select(modes: list[str] | None, reference: str | None) -> Image:
    """The image with that tag or ID or, without one, the newest with those modes."""
    if modes is None and reference is None:
        raise UsageError("Specify the modes, the image or both.")
    if modes is not None:
        modes = tools.normalize_modes(modes)
    if reference is None:
        image = find_latest(modes)
        if image is None:
            names = ",".join(modes)
            raise HdockError(
                "There is no image with the modes: {}. Build it with: {} build {}".format(
                    names, constants.APP_NAME, names
                )
            )
        return image

    image = _find_by_reference(reference)
    if modes is not None and image.modes != tuple(modes):
        raise UsageError(
            "Image {} has the modes {}, not {}.".format(
                image.tag, ",".join(image.modes), ",".join(modes)
            )
        )
    return image


def is_outdated(image: Image) -> bool:
    """Whether it is worth rebuilding before starting an engagement."""
    return clock.now() - image.built_at > timedelta(days=constants.MAX_IMAGE_AGE_DAYS)


def _find_by_reference(reference: str) -> Image:
    """Looks it up by tag, with or without repository, and then by full or abbreviated ID."""
    images = list_all()
    prefix = constants.IMAGE_REPOSITORY + ":"
    tag = prefix + reference.removeprefix("localhost/").removeprefix(prefix)
    for image in images:
        if image.tag == tag:
            return image

    matches = []
    image_id = reference.removeprefix("sha256:")
    if _ID_PATTERN.fullmatch(image_id) is not None:
        matches = [image for image in images if image.id.startswith("sha256:" + image_id)]
    if len({image.id for image in matches}) > 1:
        raise UsageError(
            "Several images have an ID starting with {}:\n{}".format(image_id, _describe(matches))
        )
    if matches:
        return matches[0]

    if images:
        raise HdockError(
            "Image {!r} does not exist. Available:\n{}".format(reference, _describe(images))
        )
    raise HdockError(
        "Image {!r} does not exist, and there are no others. Build one with: {} build MODES".format(
            reference, constants.APP_NAME
        )
    )


def _describe(images: list[Image]) -> str:
    return "\n".join("  {}  {}".format(image.tag, image.short_id) for image in images)


def _prepare_context(context: Path, packages: list[str]) -> None:
    context.mkdir()
    ignore = shutil.ignore_patterns(".gitkeep")
    with resources.as_file(resources.files("hdock") / "resources") as source:
        shutil.copy(source / "images" / "Containerfile", context)
        shutil.copytree(source / "shell", context / "shell")
        shutil.copytree(source / "scripts", context / "scripts", ignore=ignore)
    (context / "packages.txt").write_text("\n".join(packages) + "\n", encoding="utf-8")


def _tag(image_id: str, modes: list[str], built_at: datetime) -> Image:
    try:
        tag = _free_tag(modes, built_at)
        podman.tag(image_id, _full_name(tag))
        image = find_by_tag(tag)
    except PodmanError as error:
        raise PodmanError(
            "The image was built, but it could not be tagged. Its ID is {}\n{}".format(
                image_id, error
            )
        ) from error
    if image is None:
        raise PodmanError(
            "Image {} was built, but Podman does not show it with the tag {}".format(image_id, tag)
        )
    return image


def _free_tag(modes: list[str], built_at: datetime) -> str:
    # Every tag counts, including those set by hand on images without labels.
    used = set()
    for entry in podman.list_images():
        used.update(podman.names(entry))
    first = "{}:{}-{}".format(
        constants.IMAGE_REPOSITORY, "-".join(modes), built_at.strftime("%Y.%m.%d")
    )
    tag = first
    number = 2
    while _full_name(tag) in used:
        tag = "{}.{}".format(first, number)
        number += 1
    return tag


def _list() -> list[Image]:
    images = []
    for entry in podman.list_images():
        images.extend(_parse(entry))
    return images


def _parse(entry: dict[str, Any]) -> list[Image]:
    """One `Image` per tag. Empty if any label is missing or not valid."""
    labels = entry.get("Labels") or {}
    if labels.get(podman.label("managed")) != "true":
        return []
    try:
        modes = tuple(labels[podman.label("modes")].split(","))
        base_digest = labels[podman.label("base-digest")]
        built_at = datetime.fromisoformat(labels[podman.label("built-at")])
    except (KeyError, ValueError):
        return []
    if built_at.tzinfo is None:
        return []

    images = []
    prefix = _full_name(constants.IMAGE_REPOSITORY + ":")
    for name in podman.names(entry):
        if name.startswith(prefix):
            images.append(
                Image(
                    tag=name.removeprefix("localhost/"),
                    id=_full_id(entry),
                    modes=modes,
                    base_digest=base_digest,
                    built_at=built_at,
                    size=entry["Size"],
                )
            )
    return images


def _full_id(entry: dict[str, Any]) -> str:
    return "sha256:" + entry["Id"].removeprefix("sha256:")


def _full_name(tag: str) -> str:
    """Name under which Podman stores a local image."""
    return "localhost/" + tag
