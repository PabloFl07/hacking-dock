import subprocess
from pathlib import Path

import pytest
from real_podman import RealHdock

pytestmark = pytest.mark.podman

REPO = Path(__file__).parent.parent.parent


def uv(*args):
    result = subprocess.run(["uv", *args], capture_output=True, text=True, cwd=REPO, timeout=300)
    assert result.returncode == 0, result.stderr


def test_installed_package_works_outside_the_repo(light_image, tmp_path):
    """hdock installed from its package builds and creates engagements (R32).

    Case: it works in the repo, but the package lacks a resource or a dependency.
    Affects: pyproject.toml, resources
    How: the wheel is built, installed in a new environment, and build and create are used.
    """
    uv("build", "--wheel", "--out-dir", str(tmp_path / "dist"))
    uv("venv", str(tmp_path / "venv"))
    python = tmp_path / "venv/bin/python"
    wheel = next((tmp_path / "dist").glob("*.whl"))
    uv("pip", "install", "--python", str(python), str(wheel))

    command = [str(tmp_path / "venv/bin/hdock"), "--help"]
    assert subprocess.run(command, capture_output=True, cwd=tmp_path).returncode == 0

    # `hdock tui` cannot run here, without a terminal, and it only reads this file on starting.
    assert list(tmp_path.glob("venv/lib/python*/site-packages/hdock/tui/hdock.tcss"))

    installed = RealHdock(tmp_path / "lab", python)
    try:
        build = installed.run("build", "light", "--cache")
        assert build.returncode == 0, build.stderr
        workspace = installed.create("lab-one")
        assert (workspace / "notes/findings/_template.md").is_file()
        assert (workspace / "scope.yaml").is_file()
    finally:
        installed.close()
