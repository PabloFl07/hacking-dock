import pytest
from fake_podman import DIGEST

from hdock.core import images, tools
from hdock.core.errors import HdockError, PodmanError, UsageError
from hdock.core.process import Result

pytestmark = pytest.mark.usefixtures("clock")


def ignore(line):
    pass


def options_of(podman, command):
    return [options for name, options, _ in podman.calls if name == command]


def tags_of(podman):
    return [name for image in podman.images for name in image.get("Names", [])]


def test_built_image_can_be_traced(podman):
    """The image is tagged with its date, and its modes, base and time are recorded.

    Case: a label is missing and the image, although built, does not show in `hdock images`.
    Affects: core.images.build, core.podman.build
    How: build with the fake Podman; the image returned and the one list_all shows are compared.
    """
    image = images.build(["light"], ignore)
    assert image.tag == "hdock:light-2026.12.22"
    assert image.modes == ("light",)
    assert image.base_digest == DIGEST
    assert image.built_at.isoformat() == "2026-12-22T13:40:05+01:00"
    assert images.list_all() == [image]
    assert ("--build-arg", "BASE_DIGEST=" + DIGEST) in options_of(podman, "build")[0]


def test_build_receives_everything_it_installs(podman):
    """The build receives the Containerfile, the packages and the shell configuration.

    Case: a resource is not copied and the image comes out without a command log.
    Affects: core.images.build
    How: the contents of the context the fake Podman receives are checked.
    """
    images.build(["light"], ignore)
    context = podman.build_context
    assert context["packages.txt"].split() == tools.resolve_packages(["light"])
    assert {"Containerfile", "shell/zshrc", "shell/logging.zsh"} <= set(context)


@pytest.mark.parametrize(("use_cache", "expected"), [(False, 1), (True, 0)])
def test_cache_is_only_used_on_request(podman, use_cache, expected):
    """Unless requested, old layers are not reused (R7).

    Case: the tag says "today", but the packages are weeks old.
    Affects: core.images.build, core.podman.build
    How: build with and without cache; the --no-cache option is counted.
    """
    images.build(["light"], ignore, use_cache=use_cache)
    assert options_of(podman, "build")[0].count(("--no-cache", None)) == expected


def test_tag_is_never_reused(podman):
    """The next build of the day gets a new number.

    Case: the tag moves and no longer says which image a container was created from.
    Affects: core.images.build
    How: the first tag of the day and .2 already exist, the latter set by hand on an image
        without labels.
    """
    podman.add_image(["hdock:light-2026.12.22"])
    podman.add_image(["hdock:light-2026.12.22.2"], labels=None)
    assert images.build(["light"], ignore).tag == "hdock:light-2026.12.22.3"


@pytest.mark.parametrize("command", ["pull", "build"])
def test_failed_build_leaves_nothing(podman, isolated_home, command):
    """If the download or the build fails, it goes no further and nothing is left half done.

    Case: an incomplete image is tagged, or it is built on an old Kali.
    Affects: core.images.build
    How: the fake Podman fails on each command; the tags, the later commands and the
        temporary directory are checked.
    """
    podman.failures[command] = Result(1, "", "Error: no network")
    with pytest.raises(PodmanError):
        images.build(["light"], ignore)
    assert podman.commands()[-1] == command
    assert tags_of(podman) == []
    assert list((isolated_home / "tmp").iterdir()) == []


def test_interrupted_build_is_not_tagged(podman, isolated_home):
    """With Ctrl+C during the build, no new image appears.

    Case: after cancelling, `create` uses an image the user did not want.
    Affects: core.images.build
    How: on_line raises KeyboardInterrupt on receiving the first line.
    """

    def interrupt(line):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        images.build(["light"], interrupt, base_digest=DIGEST)
    assert tags_of(podman) == []
    assert list((isolated_home / "tmp").iterdir()) == []


def test_given_digest_is_the_base_of_the_image(podman):
    """With a given digest, it starts from that Kali, not from the latest.

    Case: an old image is asked to be repeated and another comes out with today's Kali.
    Affects: core.images.build
    How: a digest other than the fake Podman's; there must be no prior download.
    """
    digest = "sha256:" + "a" * 64
    assert images.build(["light"], ignore, base_digest=digest).base_digest == digest
    assert "pull" not in podman.commands()


@pytest.mark.parametrize(
    ("modes", "digest"),
    [(["foo"], None), (["light"], "abc"), (["light"], "sha256:" + "A" * 64)],
)
def test_wrong_request_does_not_reach_podman(podman, modes, digest):
    """An invalid mode or digest is rejected before starting.

    Case: Kali downloads for minutes and then it fails because of a typo.
    Affects: core.images.build
    How: mode that does not exist, malformed digest and uppercase digest.
    """
    with pytest.raises(UsageError):
        images.build(modes, ignore, base_digest=digest)
    assert podman.calls == []


def test_latest_image_has_exactly_the_requested_modes(podman):
    """The newest image with exactly those modes is chosen.

    Case: a `light` engagement is created with an image with extra tools or an outdated one.
    Affects: core.images.find_latest
    How: two `light` ones whose times, in different zones, mislead when compared as text;
        a newer one with two modes, an untagged one and another program's.
    """
    podman.add_image(["hdock:new"], built_at="2026-12-21T09:00:00+00:00")
    podman.add_image(["hdock:old"], built_at="2026-12-21T09:30:00+01:00")
    podman.add_image(["hdock:ad"], modes="ad,light", built_at="2026-12-22T10:00:00+01:00")
    podman.add_image([], built_at="2026-12-22T10:00:00+01:00")
    podman.add_image(["other:light"], built_at="2026-12-22T10:00:00+01:00")
    assert images.find_latest(["light"]).tag == "hdock:new"


@pytest.mark.parametrize(
    "reference",
    [
        "light-2026.12.22",
        "hdock:light-2026.12.22",
        "localhost/hdock:light-2026.12.22",
        "abcd" * 16,
        "sha256:" + "abcd" * 16,
        "abcdabcdabcd",
    ],
)
def test_image_is_found_by_any_of_its_names(podman, reference):
    """The image can be given by tag or by ID, full or abbreviated.

    Case: the ID shown by `hdock images` or Podman is copied and not recognized.
    Affects: core.images.select
    How: the three forms of the tag and the three of the ID, with another image alongside.
    """
    podman.add_image(["hdock:light-2026.12.21"])
    podman.add_image(["hdock:light-2026.12.22"], id="abcd" * 16)
    assert images.select(None, reference).tag == "hdock:light-2026.12.22"


def test_ambiguous_id_is_not_guessed(podman):
    """An abbreviated ID that matches two images chooses neither.

    Case: the engagement is created with the wrong image without anyone noticing.
    Affects: core.images.select
    How: two images whose ID starts the same; the error lists both.
    """
    podman.add_image(["hdock:first"], id="abcd1" + "0" * 59)
    podman.add_image(["hdock:second"], id="abcd2" + "0" * 59)
    with pytest.raises(UsageError) as error:
        images.select(None, "abcd")
    assert "hdock:first" in str(error.value)
    assert "hdock:second" in str(error.value)


@pytest.mark.parametrize("reference", ["missing", "abc"])
def test_unknown_image_shows_the_available_ones(podman, reference):
    """If the image does not exist, the error shows the ones there are.

    Case: an ID that is too short matches by chance, or it is unclear what to type.
    Affects: core.images.select
    How: a tag that does not exist and 3 digits that an image's ID starts with.
    """
    podman.add_image(["hdock:light-2026.12.22"], id="abcd" * 16)
    with pytest.raises(HdockError, match="hdock:light-2026.12.22") as error:
        images.select(None, reference)
    assert not isinstance(error.value, UsageError)


def test_modes_must_match_the_chosen_image(podman):
    """Asking for an image and modes that are not its own is an error.

    Case: the user thinks they have the `light` tools and the image does not include them.
    Affects: core.images.select
    How: image of another mode together with `light`.
    """
    podman.add_image(["hdock:ad"], modes="ad")
    with pytest.raises(UsageError, match="hdock:ad"):
        images.select(["light"], "hdock:ad")
