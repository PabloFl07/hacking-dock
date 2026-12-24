"""Runs hdock with test names, so as not to mix with the user's engagements.

The tests with real Podman launch it in a separate process.
"""

import os
from pathlib import Path

from hdock import constants

constants.CONTAINER_PREFIX = "hdock-test-"
constants.LABEL_PREFIX = "io.hdock-test"
constants.IMAGE_REPOSITORY = "hdock-test"

from hdock.cli import main  # noqa: E402
from hdock.core import paths, tools  # noqa: E402

# Podman uses XDG_DATA_HOME: it cannot be changed to keep this log apart from the real one.
if "HDOCK_TEST_LOG" in os.environ:
    paths.workspaces_log = lambda: Path(os.environ["HDOCK_TEST_LOG"])

if "HDOCK_TEST_PACKAGE" in os.environ:
    tools.resolve_packages = lambda modes: [os.environ["HDOCK_TEST_PACKAGE"]]

if __name__ == "__main__":
    main.main()
