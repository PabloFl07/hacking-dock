"""Project constants. The application name is written only here."""

APP_NAME = "hdock"

CONTAINER_PREFIX = APP_NAME + "-"
LABEL_PREFIX = "io." + APP_NAME

MIN_PODMAN_VERSION = (5, 0, 0)
MIN_SUBORDINATE_IDS = 65_536
# Recommended free bytes where Podman stores its images.
MIN_FREE_SPACE = 10 * 10**9

BASE_IMAGE = "docker.io/kalilinux/kali-rolling"
IMAGE_REPOSITORY = APP_NAME
# Prefix the Containerfile uses to announce each build step.
STEP_MARKER = "@" + APP_NAME + " "
MAX_IMAGE_AGE_DAYS = 7

WORKSPACE_TARGET = "/workspace"
SHARED_TARGET = "/shared"
