import re
import time
from datetime import datetime

import pytest
from real_podman import podman

pytestmark = pytest.mark.podman


def test_real_image_is_labelled_and_listed(real, image):
    """The built image carries its data and hdock recognizes it (R5).

    Case: Podman stores the labels another way and `create` does not find the image.
    Affects: core.images, core.podman
    How: real build; the labels are read with Podman and the image is looked up with hdock.
    """
    labels = {
        name.removeprefix("io.hdock-test."): value
        for name, value in image["Labels"].items()
        if name.startswith("io.hdock-test.")
    }
    built_at = datetime.fromisoformat(labels.pop("built-at"))
    assert 0 <= time.time() - built_at.timestamp() < 3600
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", labels.pop("base-digest"))
    assert labels == {"managed": "true", "modes": "light"}
    assert image["RepoTags"][0].removeprefix("localhost/") in real.run("images").stdout


def test_tools_work_without_privileges(real, image):
    """nmap and ping work in the container exactly as hdock creates it (R10).

    Case: a binary with capabilities does not start, or nmap tries a scan that needs root.
    Affects: resources/images/Containerfile, core.podman.create_container
    How: programs run in a real engagement against 127.0.0.1.
    """
    real.create("lab-one")
    assert real.run("start", "lab-one").returncode == 0
    scan = real.inside("lab-one", "nmap", "-v", "-p", "80", "127.0.0.1")
    assert scan.returncode == 0, scan.stderr
    assert "Connect Scan" in scan.stdout
    assert real.inside("lab-one", "ping", "-c1", "127.0.0.1").returncode == 0
    assert real.inside("lab-one", "sh", "-c", "getcap -r / 2>/dev/null").stdout == ""


def test_new_build_does_not_replace_the_previous_one(real, image):
    """Another build does not change the tag or the earlier containers (R6, R21).

    Case: an engagement in progress silently starts using other tools.
    Affects: core.images.build, core.engagements.create
    How: engagement created, second build with cache and later start.
    """
    tag = image["RepoTags"][0]
    real.create("lab-one")
    assert real.run("build", "light", "--cache").returncode == 0
    listed = [line.split()[0] for line in real.run("images").stdout.splitlines()[1:]]
    assert len(listed) == len(set(listed)) >= 2
    assert podman("image", "inspect", "--format", "{{.Id}}", tag).stdout.strip() == image["Id"]
    assert real.run("start", "lab-one").returncode == 0
    assert real.container("lab-one")["Image"] == image["Id"]


def test_missing_package_does_not_give_an_image(real, image):
    """If apt does not find a package, its error is shown and there is no new image (R8).

    Case: the build goes ahead and the image comes out without a tool.
    Affects: resources/images/Containerfile, core.images.build
    How: real build with a made-up package.
    """
    before = real.run("images").stdout
    result = real.run("build", "light", HDOCK_TEST_PACKAGE="made-up-package")
    assert result.returncode == 1
    assert "Unable to locate package made-up-package" in result.stderr
    assert real.run("images").stdout == before
